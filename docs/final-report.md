# Báo cáo cuối: DataForge

Cập nhật 2026-12-30, nhánh `feat/complete-pipeline`. Dành cho nhóm và người chấm.

## 1. Kết luận

- Luồng CSV → thiết kế → mã dbt → kiểm chứng → duyệt → warehouse → dashboard → ZIP chạy trọn trên Docker Compose, thao tác bằng giao diện web.
- Cả **bốn tình huống nghiệm thu bắt buộc** đều đạt và có test tự động trong CI.
- **Chưa kiểm chứng được chất lượng của Gemini.** Máy chạy không có khóa API, nên mọi lượt đầu-cuối dùng LLM giả lập trả về thiết kế và mã viết tay. Các con số ở mục 4 đo hệ thống kiểm chứng, không đo khả năng sinh mã của LLM.

## 2. Bài toán và kiến trúc

Người dùng đưa các file CSV thô và một yêu cầu bằng ngôn ngữ tự nhiên. Hệ thống trả về warehouse trên Postgres, dashboard Metabase và một dbt project chạy độc lập. Việc cần phán đoán nghiệp vụ luôn qua hai cổng duyệt của con người.

LLM chỉ đề xuất. Mã xác định quyết định giữ hay loại bằng cách chạy thật và so sánh kết quả. Mã sinh ra chạy trong sandbox không có Internet và không có thông tin warehouse; chỉ publisher được ghi warehouse; Metabase chỉ đọc. Chi tiết: [ARCHITECT.md](../ARCHITECT.md), [deployment.md](deployment.md).

## 3. Bốn tình huống bắt buộc

Mọi test nằm trong [test_acceptance_pipeline.py](../backend/tests/integration/test_acceptance_pipeline.py), chạy với Postgres và Metabase thật.

| # | Tình huống | Kết quả | Test |
|---|---|---|---|
| 1 | Rewrite nhanh hơn nhưng đổi kết quả | Bị loại với lý do `wrong_result`, giữ bản cũ | `test_faster_rewrite_with_another_result_is_not_kept` |
| 2 | Sửa mã sau khi đã duyệt | Phê duyệt cũ không dùng được; phải chạy lại test và duyệt lại | `test_edit_after_approval_needs_new_tests_and_a_new_approval` |
| 3 | Cùng một lô chạy hai lần | Số dòng không đổi | `test_same_batch_twice_does_not_duplicate_rows` |
| 4 | Dựng lại từ ZIP trên máy sạch | Dựng lại mart và dashboard, không gọi nền tảng | `test_exported_zip_rebuilds_without_the_platform` |

Tình huống 4 còn được làm bằng tay: giải nén vào một thư mục trống, chạy trong một Compose project mới, hai lần liên tiếp. Lần hai cập nhật đúng dashboard cũ.

## 4. Eval offline

Chạy bằng `eval/run_eval.py --agents reference`: thiết kế và mã viết tay đi qua toàn bộ hệ thống. Kết quả đầy đủ: [eval/results/2026-12-30-reference](../eval/results/2026-12-30-reference/README.md).

| Nhóm chỉ số | OULAD (10,6 triệu dòng) | TPC-H SF 0.1 |
|---|---|---|
| Hợp lệ kỹ thuật (`dbt compile`, cấu hình DAG) | Đạt | Đạt |
| Đúng dữ liệu so với đáp án viết tay | 6/6 bảng | 4/4 bảng |
| Điểm thiết kế (grain, khóa, quan hệ) | 100 | 100 |
| Test pass trên dữ liệu sạch | 100% | 100% |
| Lỗi tiêm bị phát hiện | 6/6 | 6/6 |
| Thời gian dựng các model | 27,3 giây | 6,7 giây |
| Số dòng quét | 35.279.251 | 3.795.987 |
| Bộ nhớ đỉnh của DuckDB | 508,9 MB | 398,4 MB |
| Rewrite giữ / loại | 0 / 1 (`not_faster`) | không có đề xuất |
| Số vòng sửa lỗi, token | 0, 0 (không có LLM) | 0, 0 (không có LLM) |

Cách đọc:

- Điểm thiết kế bằng 100 là hiển nhiên, vì thiết kế được chấm chính là thiết kế chuẩn. Cột này chỉ cho thấy bộ chấm chạy đúng.
- **Rewrite OULAD nằm sát ngưỡng.** Lần chạy trước cùng ngày, cùng một rewrite của `silver_enrollment` nhanh hơn 1,12 lần và được giữ; lần này không vượt ngưỡng 10% nên bị loại. Không nên coi đây là một cải thiện đã được chứng minh; xem thêm mục 5.
- Thời gian đo là thời gian dựng dữ liệu trên DuckDB, không phải tốc độ dashboard trên Postgres.
- Bộ nhớ đỉnh là số DuckDB tự báo (`system_peak_buffer_memory`). Số này có thể vượt giới hạn 256 MB đã đặt; dùng để so sánh giữa các lần chạy, không phải để biết RAM thực dùng.
- "Tương đương" chỉ được kết luận trên các bộ dữ liệu này. Số dòng quét và bộ nhớ là chỉ số tài nguyên, không quy đổi thành tiền.

**Baseline con người:** chế độ `reference` chính là pipeline viết tay, chạy cùng engine, cùng máy và cùng giới hạn tài nguyên. Khi có số liệu Gemini, so với các cột trên là so sánh hợp lệ. Dự án OULAD cũ của nhóm dùng engine khác, nên so với nó chỉ là "so sánh giữa hai hệ thống"; phép so sánh đó chưa được thực hiện.

## 5. Chạy đầu-cuối trên Compose

**OULAD đầy đủ (7 file, 10,6 triệu dòng click), thao tác bằng trình duyệt, LLM giả lập trả thiết kế và mã viết tay:**

| Bước | Thời gian |
|---|---|
| Tải và xác nhận 7 file (443 MB) | 19 giây |
| Lập hồ sơ | 41 giây |
| Build, test và đo 22 model | 60 giây (riêng `dbt build` 29 giây) |
| Đo 4 rewrite | 68 giây |
| Nạp 7 bảng, đối chiếu và chuyển phiên bản | 47 giây |
| Từ lúc mở trang đến khi có dashboard | khoảng 5 phút |

- Cả 6 đáp án viết tay khớp chính xác khi truy vấn mart trên Postgres: 32.593 lượt học, tỉ lệ rút 31,16%, 39.605.099 click, và ba bảng theo kỳ, loại bài, ngày (295 ngày). Dashboard hiện cùng các con số KPI.
- Cả 7 bảng có số dòng và checksum bằng nhau giữa DuckDB và Postgres; bảng lớn nhất 8.459.320 dòng.
- 19/19 test đạt. 4 rewrite đều bị loại: 2 vì sai dữ liệu, 2 vì không nhanh hơn. Trong đó rewrite `silver_enrollment` ở mục 4 lần này chậm hơn 3,5%, càng cho thấy mức 1,12 lần chỉ là nhiễu đo.
- Khởi động lại lần lượt Postgres, Metabase, Qdrant và ba tiến trình Airflow: mọi dịch vụ hoạt động lại sau khoảng nửa phút, dữ liệu và DAG còn nguyên.

Các kiểm tra khác trên Compose, dùng bộ dữ liệu nhỏ:

- Mã lỗi ở phiên bản 1 được vòng sửa lỗi thay bằng phiên bản 2.
- DAG được đăng ký tự động. Lô thứ hai chạy qua Airflow thay thế dữ liệu cũ: 3 dòng thành 4, không phải 7.
- `metabase_reader` đọc được, nhưng `DELETE` và `CREATE` bị từ chối.
- Sandbox chỉ kết nối được tới Postgres; Metabase, Qdrant và Internet đều bị chặn.
- Diễn tập dừng đột ngột từng tiến trình: xem [deployment.md, mục 5](deployment.md#5-phục-hồi).

## 6. Trạng thái 21 yêu cầu

"Đạt" nghĩa là có code, có test tự động và đã chạy trên Compose. "Chờ Gemini" nghĩa là phần xác định đã đạt, nhưng chất lượng nội dung do LLM sinh chưa được đo.

| FR | Nội dung | Trạng thái |
|---|---|---|
| 01 | Nạp CSV, xem trước, giữ file gốc | Đạt |
| 02 | Hồ sơ thống kê | Đạt |
| 03 | Khóa, quan hệ ứng viên, cảnh báo fan-out | Đạt |
| 04 | Thiết kế đủ sáu nội dung | Chờ Gemini |
| 05 | Hỏi lại khi mơ hồ | Chờ Gemini |
| 06 | Cổng 1 | Đạt |
| 07 | dbt ba tầng | Chờ Gemini |
| 08 | Test chỉ từ ràng buộc đã duyệt | Đạt |
| 09 | DAG từ template cố định | Đạt |
| 10 | Worker cách ly | Đạt |
| 11 | Đo từng model | Đạt |
| 12 | Rewrite có kiểm chứng | Đạt (đề xuất của LLM chưa đo) |
| 13 | Cổng 2, phê duyệt gắn phiên bản | Đạt |
| 14 | Công bố Postgres nguyên tử | Đạt |
| 15 | Dashboard Metabase, không tạo trùng | Đạt |
| 16 | Chạy lại theo lịch, không nhân đôi | Đạt |
| 17 | Dừng khi đổi schema | Đạt |
| 18 | Xuất ZIP | Đạt |
| 19 | Mở Pull Request | Chỉ kiểm tra với GitHub giả lập |
| 20 | Xác thực, phân quyền, lịch sử duyệt | Đạt |
| 21 | Khôi phục lượt đang chờ | Đạt |

## 7. Hạn chế

**Có chủ đích ở bản đầu:** chỉ snapshot thay thế toàn bộ; optimizer chỉ rewrite SQL DuckDB; ba loại card; hai vai trò; không đồng bộ ngược từ máy người dùng.

**Cần biết khi dùng:**

- Chưa có trang đăng ký, màn hình thêm thành viên, hay nút đánh dấu lô sẵn sàng mà không tạo lượt chạy; ba việc này làm qua API.
- Danh sách lượt chạy lưu trên trình duyệt. Reviewer cần link từ Engineer.
- Quyết định giữ hay loại một rewrite có mức cải thiện sát 10% có thể khác nhau giữa các lần chạy. Kết quả dữ liệu không bị ảnh hưởng vì phép so sánh tương đương luôn bắt buộc.
- Hồ sơ dữ liệu gửi cho LLM gồm tên cột, min/max và tối đa 5 giá trị mẫu mỗi cột. Đây có thể là thông tin nhạy cảm.
- Kho mẫu few-shot do nhóm tự viết, không lấy từ dự án dbt mã nguồn mở.
- Đặc tả ghi `gemini-embedding-001`, code dùng `gemini-embedding-2` theo thử nghiệm của nhóm hồi tháng 10. Nhóm cần chốt và sửa một trong hai.

## 8. Việc còn lại

| Việc | Cần gì |
|---|---|
| Chạy eval với Gemini, gồm ablation và chi phí token | Khóa API: `--agents gemini`, thêm `--ablation` |
| Bộ dữ liệu thứ ba (Olist) | Tải từ Kaggle, viết đáp án và mã tham chiếu |
| Triển khai SPA lên Vercel | Tài khoản Vercel và backend có HTTPS |
| Mở một Pull Request thật | Token GitHub và repo thử |
| Chạy CI trên GitHub | Push nhánh; workflow mới chỉ được kiểm tra từng lệnh cục bộ |
| Review độc lập | Người khác tác giả; nhánh mới chỉ được tự review |

## 9. Kịch bản demo (khoảng 10 phút)

1. Tạo dự án ở chế độ Individual, nạp CSV, chỉ ra bản xem trước và cấu hình đọc.
2. Ở Cổng 1, đọc grain và danh sách ràng buộc sẽ thành test. Duyệt.
3. Ở Cổng 2, mở phần rewrite bị loại và đọc lý do.
4. Sửa một file, lưu thành phiên bản mới. Chỉ ra rằng test chạy lại và phải duyệt lại.
5. Duyệt, mở dashboard.
6. Tải ZIP, mở `manifest.json` và so fingerprint với màn hình duyệt.
7. Mở Airflow, chỉ ra DAG của phiên bản vừa công bố.
