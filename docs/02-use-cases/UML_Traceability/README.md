# LTM15 – Bài 03.7 và 03.8

- 00_Overview: sơ đồ tổng quan các nhóm mục tiêu (không phải 8 Use Case mới).
- 01–08: sơ đồ chi tiết bao phủ 35 UC. Actor biểu diễn bằng hình chữ nhật stereotype «actor» theo UML; Participant là actor trừu tượng dùng chung Guest/Player, không là role DB. Room Host là quyền ngữ cảnh, không kế thừa cố định.
- PNG dùng chèn Word; SVG dùng phóng to; DOT là mã nguồn Graphviz có thể sửa. Chạy `dot -Tpng -Gdpi=150 input.dot -o output.png` hoặc `dot -Tsvg input.dot -o output.svg`.
- Quan hệ include/extend chỉ biểu diễn hành vi con quan trọng; không cộng các hành vi con vào 35 UC.
- Traceability_Matrix.md: 79 FR, ánh xạ UC và BR trọng tâm, ca nghiệm thu dự kiến, ánh xạ ngược UC → FR.
- DEC-39–68 chưa xác nhận; không xem là yêu cầu chính thức. P2 không cam kết triển khai.
- Chưa phải SRS/đặc tả được giảng viên phê duyệt; chưa có kết quả chạy test. PostgreSQL còn chờ phê duyệt.
