# Kiến trúc DataForge

Tài liệu này ghi các quy tắc **ranh giới** mà code phải tuân theo và luồng chạy của một pipeline. Yêu cầu nghiệp vụ nằm ở [docs/đặc tả.md](<docs/đặc tả.md>), quy ước làm việc ở tài liệu quy ước nội bộ.

## 1. Tiến trình và quyền

| Tiến trình | Entry | Settings | Được làm | Không được làm |
|---|---|---|---|---|
| API | `uvicorn --factory app.main:create_app` | `ApiSettings` | Nhận request, quản lý trạng thái, chạy LangGraph, gọi Gemini, tìm ví dụ trong Qdrant, mở Pull Request trên GitHub | Chạy mã sinh ra, ghi warehouse |
| Migrate | `alembic upgrade head` + `python -m app.db.checkpointer` | `ApiSettings` | Tạo/nâng schema `dataforge_app` và bảng checkpointer | Chạy lúc có request |
| Sandbox worker | `python -m worker.main` | `WorkerSettings` | Chạy dbt/DuckDB do LLM sinh trong tiến trình con bị giới hạn | Giữ DSN warehouse, ra Internet (mạng `sandbox` là `internal`) |
| Publisher | `python -m worker.publisher_main` | `PublisherSettings` | Ghi warehouse, gọi Metabase API | Chạy mã do LLM sinh, nạp code gọi LLM |
| Airflow | `airflow scheduler` / `dag-processor` / `api-server` | biến `AIRFLOW__*`, `DATAFORGE_BACKEND_URL`, `DATAFORGE_SERVICE_TOKEN` | Chạy lại pipeline đã duyệt bằng `/opt/dbt-venv/bin/dbt`; hỏi backend lô nào chạy tiếp và nhờ backend xếp job công bố | Giữ DSN warehouse hoặc DSN database ứng dụng, nạp Python tùy ý |

## 2. Quy tắc phụ thuộc giữa package

```
main ──> api, services, graph, agents.llm, retrieval (Qdrant)
retrieval ──> agents.llm (dùng chung cấu hình client Gemini)
api ──> services, graph, export, metabase.cards
services ──> graph, export, codegen, metabase.cards, jobs
graph ──> agents ──> (Gemini)
  │  └──> codegen, profiler, compare, optimizer, metabase.cards, jobs
  ├──> services.approvals, services.pipelines
  └──> jobs (enqueue) ──> worker (qua bảng jobs, không import trực tiếp)
worker ──> jobs, services.approvals, services.batches, services.pipelines
  └──> profiler, compare, codegen, publisher, metabase
export ──> metabase, publisher
airflow ──> api (HTTP, service token) và volume dùng chung; không import code backend
```

Để dễ đọc, sơ đồ bỏ qua `app.db`, `app.core`, `app.ingest` và các file `schemas.py`.

- `services` và `graph` import lẫn nhau ở mức package nhưng không tạo vòng: `services.approvals`, `services.batches` và `services.pipelines` **không import** `app.graph`. Chỉ các module này được `graph` và `worker` dùng.
- `worker` **không import** `app.graph`, kể cả gián tiếp. Thứ cả hai bên cần nằm ở `app.jobs`: `kinds.py` giữ tên mọi loại job, `reports.py` giữ định dạng báo cáo và `build_failure` kết luận một bản build đạt hay không. `tests/unit/test_process_boundaries.py` kiểm tra hai tiến trình worker không nạp graph, agent hay thư viện Gemini.
- `profiler`, `compare`, `optimizer.judge`, `codegen`, `publisher`, `metabase`, `worker` **không import** `app.agents` (trừ `app.agents.schemas`).
- Về dữ liệu nguồn, `app.agents` chỉ nhận `DataProfile` (thống kê và vài giá trị mẫu mỗi cột); không bao giờ nhận đường dẫn file hay bảng dữ liệu. Thông báo lỗi gửi lại cho Codegen phải qua `without_data_values`.
- `app.graph.builder.build_graph` không import FastAPI; test, worker và eval có thể dựng graph với `InMemorySaver`.
- Chỉ `worker/publisher_main.py` tạo `PublisherSettings`; `worker/publishing.py` nhận nó qua tham số.

## 3. Ba file `schemas.py`

| File | Vai trò | Ai dùng |
|---|---|---|
| `app/api/schemas.py` | Hợp đồng HTTP (request/response DTO) | Router và frontend (`src/api/types.ts` phải khớp) |
| `app/agents/schemas.py` | Structured output của LLM, gồm `DataDesign` được duyệt ở Cổng 1 | Agent, codegen, graph, metabase, export, worker, `app/api/schemas.py` |
| `app/profiler/schemas.py` | Hồ sơ dữ liệu nội bộ, thứ duy nhất về dữ liệu được gửi cho LLM | Profiler, Modeler, Codegen, graph |

`app.agents` không import DTO HTTP. Chiều ngược lại chỉ có một ngoại lệ: API dùng thẳng `DataDesign` và `GeneratedFile`, vì người dùng xem và sửa đúng đối tượng được duyệt ở hai cổng. Chuyển đổi khác thì viết hàm map ở `services/`.

## 4. Chủ sở hữu schema của từng database

Một instance Postgres, mỗi database chỉ có **một** chủ sở hữu schema:

| Database | Chủ sở hữu | Cách migrate |
|---|---|---|
| `dataforge_app` (bảng ứng dụng) | Alembic | `backend/migrations/`; `app/db/models.py` là nguồn |
| `dataforge_app` (bảng `checkpoint*`) | LangGraph | `AsyncPostgresSaver.setup()`; `migrations/env.py` bỏ qua qua `include_name` |
| `airflow` | Airflow | `airflow db migrate` (service `airflow-init`) |
| `metabase` | Metabase | Tự migrate khi khởi động |
| `dataforge_warehouse` | Publisher | Schema sinh động theo phiên bản; không dùng Alembic |

## 5. Mạng Compose

- `default`: mọi service trừ `sandbox-worker`.
- `sandbox` (`internal: true`): chỉ `postgres` và `sandbox-worker`. Sandbox worker không có đường ra Internet và không thấy Qdrant, Metabase, Airflow.
- Trình duyệt gọi backend từ địa chỉ khác (SPA trên Vercel) phải nằm trong `DATAFORGE_CORS_ORIGINS`.

## 6. Luồng chạy của một lượt thiết kế

LangGraph lo việc *viết* pipeline. Nguồn: `app/graph/builder.py`.

```mermaid
flowchart TD
  profile["profile<br/>sandbox: thống kê dữ liệu"] --> modeler
  modeler["modeler<br/>star schema, rồi dashboard"] -- "thiếu thông tin" --> clarify["clarify<br/>hỏi Engineer"]
  clarify --> modeler
  modeler --> design_gate{"design_gate<br/>Cổng 1: Engineer"}
  design_gate -- "trả lại" --> modeler
  design_gate -- "duyệt" --> codegen
  codegen -- "vi phạm guard" --> codegen
  codegen --> execute["execute<br/>sandbox: dbt build và test"]
  execute -- "lỗi" --> codegen
  execute -- "đạt" --> optimize
  execute -- "bản người dùng sửa hoặc đã tối ưu" --> code_gate
  optimize --> benchmark["benchmark<br/>sandbox: đo và so sánh"]
  benchmark -- "có bản viết lại tốt hơn" --> execute
  benchmark -- "không có" --> code_gate{"code_gate<br/>Cổng 2: Reviewer"}
  code_gate -- "trả lại" --> codegen
  code_gate -- "sửa code" --> execute
  code_gate -- "duyệt" --> publish["publish<br/>publisher: nạp warehouse"]
  publish --> dashboard["dashboard<br/>publisher: Metabase"]
```

- Node có chữ *sandbox* hoặc *publisher* chỉ xếp job rồi tạm dừng (`interrupt`). Tiến trình tương ứng chạy job; API đọc kết quả từ bảng `jobs` và cho graph chạy tiếp.
- `modeler` gọi LLM theo hai bước: star schema trước, dashboard sau. Ở mỗi bước, `app/agents/completeness.py` so kết quả với hồ sơ dữ liệu và yêu cầu bổ sung khi còn thiếu. Nội dung thiết kế luôn suy ra từ dữ liệu và yêu cầu của dự án.
- Số lần Codegen sửa lỗi có giới hạn (`max_fix_attempts`). Hết lượt thì lượt chạy thất bại; riêng bản đã tối ưu bị lỗi thì quay về bản trước tối ưu.
- Công bố lỗi không làm mất phiên bản đang phục vụ. Người dùng chạy lại riêng bước `publish` hoặc `dashboard`.

## 7. Luồng chạy theo lịch

Airflow lo việc *chạy lại* đúng phiên bản đã duyệt, không gọi LLM.

1. Sau khi `publish` thành công, backend chép phiên bản đó vào thư mục `approved` và trỏ `dag_config.json` tới nó.
2. DAG `dataforge_<pipeline_id>` hỏi backend lô tiếp theo (`find_batch`). Không có lô mới thì bỏ qua; schema thay đổi thì dừng để Engineer xem.
3. `dbt_build` dựng lại từ đầu trong workspace riêng của lô.
4. `publish` nhờ backend xếp job `scheduled_publish`; publisher nạp warehouse.

Cách dựng, volume và phục hồi job: [docs/deployment.md](docs/deployment.md).
