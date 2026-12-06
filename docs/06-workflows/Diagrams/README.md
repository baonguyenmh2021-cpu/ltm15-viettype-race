# LTM15 Workflow Design v1.0 (dự thảo)
25 sơ đồ Activity-style, phân vai bằng nhãn trên node; không phải UML Swimlane hình thức đầy đủ. Nhánh nét đứt biểu thị kết quả ngoại lệ/tạm dừng hoặc chuyển sang workflow khác, không phải mặc định kết thúc toàn hệ thống. Xem mô tả trong Word để biết hành vi tiếp theo.
Mỗi sơ đồ có PNG, SVG và DOT. Chỉnh DOT bằng Graphviz hoặc Graphviz Online; lệnh `dot -Tsvg WF-01.dot -o WF-01.svg`.
Không có mã triển khai mạng. Các quy ước DEC-39–130 chưa xác nhận đầy đủ.
