# Triển khai DataForge

Tài liệu cho người dựng và vận hành hệ thống. Ranh giới quyền của từng tiến trình: [ARCHITECT.md](../ARCHITECT.md).

## 1. Thành phần

| Thành phần | Chạy ở đâu | Cổng | Volume | Mạng |
|---|---|---|---|---|
| SPA (React) | Vercel hoặc máy chủ file tĩnh bất kỳ | 443 | – | Trình duyệt gọi thẳng backend |
| `backend` | Container | 8000 | `dataforge-data:/data` | `default` |
| `sandbox-worker` | Container chỉ đọc, 3 GB RAM, 2 CPU | – | `dataforge-data:/data` | chỉ `sandbox` (không có Internet) |
| `publisher` | Container | – | `dataforge-data:/data:ro` | `default` |
| `airflow-api-server`, `airflow-scheduler`, `airflow-dag-processor` | 3 container, chung một image | 8080 | `dataforge-data:/data`, `airflow/dags` (chỉ đọc) | `default` |
| `postgres` | Container | 5432 | `postgres-data` | `default` và `sandbox` |
| `qdrant` | Container | 6333 | `qdrant-data` | `default` |
| `metabase` | Container | 3000 | lưu trong Postgres | `default` |
| `migrate`, `airflow-init` | Chạy một lần rồi thoát | – | – | `default` |

`dataforge-data` phải là volume bền vững: nó chứa CSV gốc, manifest lô, mã và báo cáo của từng phiên bản. Không dùng filesystem tạm của container (ví dụ Cloud Run) cho volume này. Worker, publisher và Airflow phải cùng thấy một volume, nên cách đơn giản nhất là đặt chúng trên cùng một máy.

## 2. Dựng backend và các dịch vụ

Yêu cầu: Docker có plugin Compose, nên có ít nhất 8 GB RAM, và máy chủ chạy Linux kernel 6.2 trở lên có bật Landlock (Docker Desktop hiện tại đáp ứng). Thiếu Landlock ABI 3 thì sandbox từ chối chạy thay vì chạy không có bảo vệ.

```bash
cp .env.example .env
docker compose up -d --build
```

Điền `.env` trước khi chạy:

| Biến | Ghi chú |
|---|---|
| `POSTGRES_PASSWORD`, `DATAFORGE_APP_PASSWORD`, `AIRFLOW_DB_PASSWORD`, `METABASE_DB_PASSWORD`, `PUBLISHER_PASSWORD`, `METABASE_READER_PASSWORD` | Đổi hết giá trị mẫu. Chỉ dùng chữ và số vì mật khẩu nằm trong URL kết nối. Chỉ có tác dụng ở lần đầu tạo volume `postgres-data` |
| `DATAFORGE_JWT_SECRET`, `AIRFLOW_JWT_SECRET`, `DATAFORGE_SERVICE_TOKEN` | Chuỗi ngẫu nhiên dài, ví dụ `openssl rand -hex 32`. Không để `change-me` |
| `DATAFORGE_GEMINI_API_KEY` | Bắt buộc. Thiếu khóa thì lượt chạy dừng ở bước Modeler |
| `GOOGLE_GEMINI_BASE_URL` | Để trống để gọi thẳng Google. Chỉ điền khi khóa phải đi qua một gateway tương thích Gemini |
| `METABASE_ADMIN_EMAIL`, `METABASE_ADMIN_PASSWORD` | Publisher dùng để thiết lập Metabase lần đầu. Metabase từ chối mật khẩu yếu |
| `METABASE_PUBLIC_URL` | Địa chỉ Metabase mà người dùng mở được; đây là phần đầu của link dashboard |
| `DATAFORGE_CORS_ORIGINS` | Danh sách JSON các địa chỉ của SPA, ví dụ `["https://dataforge.example.com"]` |
| `DATAFORGE_GITHUB_TOKEN` | Chỉ cần khi mở Pull Request; quyền ghi nội dung và pull request trên repo đích |

Không mở các cổng 5432, 6333 và 8080 ra Internet. Đặt HTTPS trước cổng 8000 và 3000.

**Tài khoản Airflow:** image dùng trình xác thực đơn giản của Airflow 3. Tài khoản là `admin`, mật khẩu được sinh ngẫu nhiên và in một lần trong log:

```bash
docker compose logs airflow-api-server | grep -i password
```

## 3. Triển khai SPA lên Vercel

SPA chỉ là file tĩnh, không có serverless function. [frontend/vercel.json](../frontend/vercel.json) đã khai báo rewrite cho định tuyến phía trình duyệt.

1. Tạo dự án Vercel với thư mục gốc `frontend/`, lệnh build `npm run build`, thư mục ra `dist`.
2. Đặt biến build `VITE_API_BASE_URL=https://<địa chỉ backend>/api`.
3. Thêm địa chỉ Vercel vào `DATAFORGE_CORS_ORIGINS` rồi chạy `docker compose up -d backend`.

Bước này chưa được thực hiện trên tài khoản Vercel thật. Bản build production đã được kiểm tra cục bộ bằng `vite preview`.

## 4. Kiểm tra sau khi dựng

```bash
curl --fail http://localhost:8000/api/health
docker compose ps
docker compose exec sandbox-worker env | grep -Ei "warehouse|metabase|gemini"
```

Lệnh cuối phải không in ra gì: sandbox worker không được giữ thông tin warehouse, Metabase hay Gemini.

## 5. Phục hồi

Mọi trạng thái cần thiết nằm trong Postgres (checkpoint LangGraph, bảng `jobs`, phê duyệt) và trong volume `dataforge-data`. Mọi service chạy dài hạn đều có `restart: unless-stopped`.

| Sự cố | Hệ thống làm gì | Người vận hành làm gì |
|---|---|---|
| Backend chết hoặc khởi động lại | Đọc lại checkpoint. Lượt đang chờ duyệt vẫn ở đúng cổng, cùng fingerprint | Không cần làm gì |
| Sandbox worker chết giữa lúc build | Hết hạn lease (`DATAFORGE_LEASE_SECONDS`, mặc định 300 giây), job được nhận lại và tăng số lần thử | Không cần làm gì |
| Publisher chết giữa lúc nạp | Dashboard vẫn đọc phiên bản cũ; job được nhận lại khi hết lease | Nếu lượt báo lỗi: bấm **Retry publishing** |
| Metabase lỗi khi dựng dashboard | Dữ liệu đã công bố giữ nguyên | Bấm **Retry dashboard**; không nạp lại dữ liệu, không tạo bản trùng |
| Airflow scheduler dừng | Không có lượt theo lịch nào chạy trong lúc dừng | Khởi động lại; lô chưa chạy sẽ được chọn ở lượt sau |
| Lô mới đổi schema | Task `find_batch` fail, không công bố gì | Engineer tạo lượt chạy mới cho lô đó và duyệt lại thiết kế |

Lease ngắn hơn thì phục hồi nhanh hơn, nhưng nhịp heartbeat cộng thời gian chờ database phải nhỏ hơn lease; worker từ chối khởi động nếu sai.

**Diễn tập ngày 2026-12-30** trên Compose đầy đủ, lease đặt 30 giây, LLM giả lập:

| Thao tác | Kết quả |
|---|---|
| `docker kill` worker và backend giữa lúc build, rồi khởi động lại | Job được nhận lại ở lần thử 2 sau khoảng 40 giây; lượt chạy tới Cổng 2 |
| Khởi động lại backend tại Cổng 2 | Cùng fingerprint, vẫn duyệt được |
| Khởi động lại publisher lúc đang công bố | Công bố xong, không trùng dữ liệu |
| Khởi động lại lần lượt Postgres, Metabase, Qdrant và ba tiến trình Airflow (lease 300 giây, dữ liệu OULAD) | Mọi dịch vụ hoạt động lại sau khoảng 30 giây; mart và DAG còn nguyên |

Diễn tập lặp lại được ở Cổng 1: [testing/backend-restart.md](testing/backend-restart.md).

## 6. Sao lưu và nâng cấp

- Sao lưu cùng lúc `postgres-data` (dùng `pg_dumpall`) và `dataforge-data`. Thiếu một trong hai thì phiên bản đã duyệt không còn đủ bằng chứng.
- `docker compose down -v` xóa cả hai volume. Không dùng lệnh này trên bản đang phục vụ.
- Nâng cấp: `docker compose up -d --build`. Service `migrate` chạy Alembic trước khi backend, worker và publisher khởi động.
- dbt-core, dbt-duckdb, DuckDB và Airflow chỉ nâng cùng nhau, sau đó build lại cả hai image.
