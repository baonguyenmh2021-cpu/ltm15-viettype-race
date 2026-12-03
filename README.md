# LTM15 — VietType Race

## 1. Giới thiệu

Ứng dụng đua gõ phím tiếng Việt nhiều người qua mạng LAN — Đồ án môn Lập trình mạng.

## 2. Thành viên và phân công dự kiến

| Thành viên | Module phụ trách | Git Branch |
|---|---|---|
| Nguyên | Network, Protocol, Authentication, Integration | feature_branch_Nguyen |
| Hằng | Lobby, Room, Race Engine | feature_branch_Hang |
| Huyền | Typing, Scoring, Practice, Profile | feature_branch_Huyen |
| My | Synchronization, Canvas, Chat, Experiments | feature_branch_My |
| Trang | Database, Ranking, Administration | feature_branch_Trang |

## 3. Technology Stack

- Python 3.12.10
- TCP Socket và UDP Broadcast
- Threading, Queue, Lock
- Tkinter, ttk và Canvas
- PostgreSQL 18 / SQLite
- Docker và Docker Compose
- Tailscale
- unittest
- Git và GitHub

## 4. Project Structure

- `server/`: Xử lý kết nối và nghiệp vụ Server.
- `client/`: Giao diện và kết nối Client.
- `common/`: Protocol và thành phần dùng chung.
- `database/`: SQL và dữ liệu mẫu.
- `docker/`: Cấu hình triển khai Database.
- `tests/`: Kiểm thử tự động.
- `experiments/`: Thực nghiệm mạng.
- `docs/`: Tài liệu dự án.
- `assets/`: Tài nguyên giao diện.
- `data/`: Dữ liệu vận hành cục bộ.
- `tools/`: Công cụ hỗ trợ.

## 5. Thiết lập môi trường

Tạo Python Virtual Environment:

    py -3.12 -m venv .venv

Cài đặt dependencies:

    .venv\Scripts\python.exe -m pip install -r requirements.txt

## 6. Docker PostgreSQL

Môi trường PostgreSQL thử nghiệm:

- Database: ltm15_viettype_race
- Host: 127.0.0.1
- Port: 5433

Sao chép `.env.example` thành `.env` nếu chưa có và thiết lập mật khẩu riêng.

Khởi động Database:

    docker compose up -d --wait

Kiểm tra:

    docker compose ps

Dừng Database:

    docker compose stop

Không sử dụng `docker compose down -v` tùy tiện vì có thể làm mất dữ liệu.

## 7. Git Workflow

- main: Phiên bản ổn định.
- develop: Nhánh tích hợp.
- feature_branch_*: Nhánh phát triển cá nhân.

Mỗi thành viên làm việc trên nhánh được phân công, kiểm thử và tạo Pull Request vào develop.

## 8. Quy định chung

- Không commit .env, .venv, mật khẩu hoặc dữ liệu vận hành.
- Không tự ý thay đổi Protocol dùng chung.
- Tái sử dụng mã nguồn bài tập nhóm theo yêu cầu giảng viên.
- Kiểm thử và review trước khi merge.

## 9. Trạng thái dự án

- Đã thiết kế hệ thống và cấu trúc thư mục v1.2.
- Đã kiểm thử môi trường Docker PostgreSQL trên máy tích hợp.
- Chưa triển khai Schema và Repository nghiệp vụ.
- Chưa nghiệm thu kết nối Tailscale giữa các thành viên.
- Chưa hoàn thành kiểm thử hệ thống.

PostgreSQL hiện là môi trường thử nghiệm, việc sử dụng chính thức phụ thuộc vào sự chấp thuận của giảng viên.