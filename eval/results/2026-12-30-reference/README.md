# Eval ngày 2026-12-30, chế độ `reference`

Thiết kế và mã viết tay trong `eval/golden/*/reference` chạy qua toàn bộ hệ thống. Không gọi LLM.

| Mục | Giá trị |
|---|---|
| Dữ liệu | OULAD đầy đủ (7 CSV, checksum trong `eval/golden/oulad/metadata/source_manifest.json`); TPC-H SF 0.1 sinh bằng DuckDB |
| Engine | DuckDB 1.5.5, 2 luồng, giới hạn bộ nhớ 256 MB mỗi kết nối |
| Máy | Docker Desktop trên Windows 11 (WSL2); hai tác vụ chạy lần lượt |

Lệnh, chạy trong `backend/` trên Linux. Lệnh đầu tính bảng đáp án từ CSV gốc bằng SQL viết tay trong `task.json`; các bảng này không nằm trong repo:

```bash
PYTHONPATH=. python ../eval/run_eval.py --data-root <thư mục CSV> --write-expected
PYTHONPATH=. python ../eval/run_eval.py --data-root <thư mục CSV> --agents reference
```

[scores.json](scores.json) là lần chạy cuối. Một lần chạy trước cùng ngày cho kết quả đúng dữ liệu, điểm thiết kế và bắt lỗi giống hệt. Khác biệt duy nhất về phán quyết: rewrite của `silver_enrollment` khi đó nhanh hơn 1,12 lần và được giữ, còn lần này bị loại vì `not_faster`. Thời gian model của hai lần là 26,96 và 27,28 giây (OULAD), 6,79 và 6,72 giây (TPC-H).
