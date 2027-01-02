# Hướng dẫn sử dụng

Dành cho **Engineer** (nạp dữ liệu, duyệt thiết kế, sửa mã) và **Reviewer** (duyệt mã trước khi công bố). Tên nút giữ nguyên tiếng Anh như trên giao diện.

## 1. Tài khoản và dự án

- Bản đầu chưa có trang đăng ký. Quản trị viên tạo tài khoản bằng `POST /api/auth/register` (xem `/docs` của backend); mật khẩu từ 15 ký tự.
- Tạo dự án ở trang **Projects**. Chọn **Review mode**:
  - **Individual**: một người làm cả hai vai trò. Lịch sử duyệt ghi rõ là không có review độc lập.
  - **Team**: người duyệt mã phải khác Engineer.
- Thêm thành viên cho dự án **Team**: Engineer mở trang dự án, nhập email và vai trò ở mục **Add a team member**. Người được thêm phải có tài khoản trước, và một người không giữ cả hai vai trò.
- Mọi thành viên xem được danh sách ở mục **Members**; Engineer bấm **Remove** để gỡ người khác. Dự án luôn giữ ít nhất một Engineer. Muốn đổi vai trò thì gỡ rồi thêm lại, nhưng ai đã quyết định ở Gate 1 của một lượt chạy thì không được duyệt Gate 2 của lượt đó.
- Danh sách lượt chạy được lưu trên trình duyệt của từng người. Engineer cần gửi link lượt chạy cho Reviewer.

## 2. Engineer

### Nạp dữ liệu
1. Mở dự án, bấm **Upload & request**.
2. Chọn **tất cả** file CSV của lô trong một lần. File gốc được lưu nguyên vẹn.
3. Với từng file, xem bản xem trước, sửa encoding, dấu phân cách, ký hiệu null hoặc định dạng ngày nếu hệ thống đoán sai, rồi xác nhận.
4. Đánh dấu **This batch is complete**, viết yêu cầu phân tích, bấm **Start profiling**.

Mặc định, hệ thống thiết kế đầy đủ nhất mà dữ liệu cho phép: fact ở mức chi tiết nhất, mọi bảng liên quan, 8 đến 16 dimension (thực thể, phân loại, và các khoảng giá trị có thứ tự như nhóm giá hay nhóm tuổi), 12 đến 20 chỉ số, và dashboard từ 4 trang trở lên. Mỗi trang trả lời một câu hỏi, có hàng KPI rồi tới biểu đồ (đường, cột, kết hợp cột với đường, heatmap, bảng xếp hạng, scatter); trang cuối **Definitions** giải thích từng chỉ số. Dữ liệu nhỏ hoặc ít cột thì thiết kế nhỏ hơn. Một yêu cầu ngắn chỉ cho biết trọng tâm, không thu hẹp phạm vi. Nếu bạn cần ít hơn hoặc cần cách tính riêng, hãy ghi rõ. Ví dụ: "Doanh thu theo tuần và khu vực, không tính đơn đã hủy; doanh thu là `amount` sau hoàn tiền".

### Trả lời câu hỏi
Khi dữ liệu không đủ để quyết định cách tính, Modeler hỏi thay vì đoán. Chỉ cần trả lời câu nào bạn có yêu cầu riêng, rồi bấm **Send answers to the Modeler**. Câu để trống sẽ dùng phương án đầy đủ hợp lý nhất, và phương án đó được ghi ở mục **Assumptions** của thiết kế để bạn kiểm tra ở cổng 1.

### Cổng 1: duyệt thiết kế
Kiểm tra sáu nội dung: grain, khóa và quan hệ, định nghĩa chỉ số, quy tắc làm sạch, quy tắc cập nhật, dashboard. Bạn có thể:
- **Approve** để sinh mã;
- sửa trực tiếp rồi duyệt bản đã sửa. Với card `combo`, **Second metric** là đường vẽ trên các cột và phải cùng bảng fact với chỉ số chính; với card `scatter`, nó là trục dọc; với card `heatmap`, **Second dimension** là chiều nằm ngang. Mỗi khoảng của một dimension gồm **Label** và **Condition**, xét từ trên xuống, dòng khớp đầu tiên thắng; giá trị thiếu tự vào nhóm `Unknown`;
- **Send back to the Modeler** kèm nhận xét.

Mục **Constraints that become required tests** quyết định bộ test. Chỉ giữ những gì *bắt buộc* đúng về nghiệp vụ. Một điều tình cờ đúng trong lô này sẽ làm lô sau bị chặn.

Luôn đọc lại grain của từng fact trước khi duyệt. Sai grain làm mọi chỉ số phía sau sai theo.

### Theo dõi
Trang lượt chạy hiện từng bước, kết quả test và số đo từng model (thời gian, số dòng quét, bộ nhớ đỉnh). Nếu mã không chạy được, hệ thống tự sửa trong số lần cho phép; mỗi lần là một phiên bản mới.

### Sửa mã
Ở Cổng 2 hoặc sau khi công bố, sửa file trong editor rồi bấm **Save as new version**. Phiên bản mới phải chạy lại test và được duyệt lại; phê duyệt cũ không dùng được cho mã mới.

## 3. Reviewer

Mở link lượt chạy, tới **Code and evidence**:

1. **Mã**: so với phiên bản trước. Đọc phép join và điều kiện lọc trước tiên.
2. **Test**: phải đạt hết. Xem số dòng bị cách ly và lý do.
3. **Rewrite**: mỗi đề xuất ghi rõ giữ hay loại. Lý do loại gồm sai dữ liệu, lỗi chạy, không nhanh hơn, quá thời gian.
4. **Dashboard**: trang, chỉ số và chiều của từng card.

Rồi **Approve**, hoặc **Send back to Codegen** kèm nhận xét cụ thể.

Số đo thời gian là thời gian dựng dữ liệu trên DuckDB. Nó không cho biết dashboard nhanh hơn hay không. "Tương đương" chỉ được kết luận trên lô dữ liệu này.

Sau khi duyệt, hệ thống nạp mart vào staging, đối chiếu, rồi mới chuyển phiên bản đang phục vụ. Nếu lỗi, dashboard vẫn dùng dữ liệu cũ; bấm **Retry publishing** hoặc **Retry dashboard**.

## 4. Chạy lại theo lịch

Phiên bản đã công bố được đăng ký thành DAG Airflow, chạy mỗi ngày. Tải lô mới gồm cùng tên file, xác nhận cấu hình và đánh dấu đủ file; DAG sẽ chọn lô đó ở lượt sau.

- Dữ liệu mới **thay thế toàn bộ** dữ liệu cũ. Chạy cùng một lô hai lần không nhân đôi.
- Test fail thì không công bố gì.
- Lô có schema khác thì DAG dừng. Tạo lượt chạy mới cho lô đó.

Bản đầu chưa có nút đánh dấu lô sẵn sàng mà không tạo lượt chạy. Dùng `POST /api/projects/{project_id}/batches/{batch_id}/ready`.

## 5. Nhận mã nguồn

Trang **Export** luôn đưa ra phiên bản mới nhất đã duyệt:

- **Download ZIP**;
- **Open pull request** vào repo bạn chỉ định (hệ thống không tự merge);
- sao chép từng file.

ZIP và Pull Request có cùng nội dung.

## 6. Dựng lại từ ZIP trên máy sạch

Cần Docker có plugin Compose và các file CSV gốc. Không cần DataForge.

1. Giải nén, chép `.env.example` thành `.env` và điền mọi giá trị trống. `PUBLISHER_PASSWORD` chỉ dùng chữ và số; mật khẩu admin Metabase phải đủ mạnh.
2. Đặt các file trong `source_manifest.json` vào `data/raw/`, giữ nguyên tên.
3. Chạy:

   ```bash
   docker compose up -d --wait postgres metabase
   docker compose run --build --rm pipeline
   ```

Dòng cuối là địa chỉ dashboard. Chạy lại với cùng file sẽ thay thế mart và cập nhật đúng dashboard đó. Bản bạn sửa trên máy mình là nhánh độc lập, không nằm trong phê duyệt và không đồng bộ ngược về DataForge.
