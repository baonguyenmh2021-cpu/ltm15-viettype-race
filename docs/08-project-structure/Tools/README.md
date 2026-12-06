# LTM15 — cấu trúc dự thảo

Chạy CMD tại checkout hiện có. Trước tiên kiểm tra `git status` và lưu công việc đang làm. Đối chiếu Bài tập 7 (và phụ thuộc 4–6), giữ mã lỗi cũ và chạy test baseline trước khi chuyển code.

`py -3.12 "<đường dẫn>\create_structure.py" --root .` (preview)

Thêm `--apply` khi đã kiểm tra danh sách. Chỉ tạo thư mục và __init__.py thiếu, không viết module nghiệp vụ, không sửa Git, không cài package, không copy SQL. Git không theo dõi thư mục rỗng. Không chạy trong checkout có người khác đang sửa cấu trúc.

file_catalog.csv là danh mục dự kiến, project_tree.txt là cây đích (không phải danh sách hiện có). P1/P2 có thể hoãn. Cột Core chỉ nghĩa nền tảng/phạm vi chính dự kiến, không khẳng định tất cả FR thuộc P0. SQLite mặc định tuân thủ đề; PostgreSQL chờ duyệt. Không chứa mã nhóm/secret.
