# LTM15 — VietType Race

Ứng dụng **đua gõ phím tiếng Việt nhiều người chơi qua mạng LAN / VPN (Tailscale)** — Đồ án môn **Lập trình mạng (LTM15)**.

Hệ thống xây dựng theo mô hình **Client–Server** sử dụng **TCP Socket** (giao thức tự định nghĩa **VTRP v1.0**) kết hợp **UDP Broadcast** để tự động tìm kiếm máy chủ trong mạng LAN, đồng bộ tiến độ thời gian thực qua **Single-Writer Coordinator** và lưu trữ dữ liệu bằng **PostgreSQL 18** (chạy qua Docker Compose).

> Tài liệu chi tiết về thiết kế tổng thể, luồng xử lý đa luồng, giao thức VTRP, **kiến trúc thư mục chi tiết** và **bảng phân công công việc đầy đủ của 5 thành viên** được trình bày tại: **[kiến trúc hệ thống.md](ki%E1%BA%BFn%20tr%C3%BAc%20h%E1%BB%87%20th%E1%BB%91ng.md)**

---

## 1. Tính năng chính đã hoàn thiện

### Kết nối & Xác thực
- Tự động tìm kiếm Server trong mạng LAN bằng **UDP Broadcast** (`DISCOVER` / `HERE`) có cơ chế thử lại (retry) hoặc kết nối thủ công qua IP/Port (hỗ trợ cả mạng LAN nội bộ và Tailscale).
- Hỗ trợ 3 vai trò người dùng: **GUEST** (chơi nhanh không cần tài khoản), **PLAYER** (đăng ký / đăng nhập tài khoản PostgreSQL với băm mật khẩu `PBKDF2-HMAC-SHA256`), và **ADMIN** (quản trị hệ thống).
- Cơ chế Heartbeat (`PING` / `PONG` mỗi 10 giây, timeout 30 giây) và thoát phiên an toàn (`LOGOUT`, `QUIT`).

### Sảnh chờ, Phòng đua & Đua gõ tiếng Việt thời gian thực
- Tạo phòng **PUBLIC** hoặc **PRIVATE** (có mật khẩu), tìm kiếm/làm mới danh sách phòng, thiết lập độ khó văn bản (`EASY` 50–100 ký tự, `MEDIUM` 101–250 ký tự, `HARD` 251–500 ký tự).
- Điều phối trạng thái sẵn sàng (`READY` / `UNREADY`), đếm ngược `3..2..1..GO!`, tự động hủy hoặc bắt đầu theo timer trên Server.
- Chuẩn hóa tiếng Việt **Unicode NFC**, bộ máy kiểm tra gõ (`TypingEngine`), giới hạn tần suất gửi tiến độ phía Client (`ProgressLimiter` tối đa 5 `PROGRESS`/giây) và gom broadcast trạng thái đường đua từ Server mỗi **200 ms** (`RACE` snapshot) hiển thị trên `RaceCanvas`.
- Tính điểm **WPM** và **độ chính xác (%)**, phân hạng tie-break theo thời điểm hoàn thành, ghi nhận **DNF** khi mất kết nối / rời phòng / quá giờ (`180s`), và lưu kết quả bất đồng bộ qua `DbWriter`.

### Luyện tập đơn, Tương tác & Hồ sơ cá nhân
- **Luyện tập đơn (Solo Practice)**: luyện gõ độc lập theo độ khó, lưu lịch sử luyện tập vào bảng `solo_results` (tách biệt hoàn toàn khỏi bảng xếp hạng đối kháng).
- **Trực tuyến & Chat**: xem danh sách người chơi đang online (`LIST_ONLINE`, push `ONLINE_UPDATE`), chat trong phòng (`CHAT_ROOM`) và nhắn tin riêng (`CHAT_PRIVATE`).
- **Hồ sơ & Thành tích**: cập nhật tên hiển thị (`UPDATE_PROFILE`), đổi mật khẩu (`CHANGE_PASSWORD`), xem **Bảng xếp hạng tuần** (`GET_LEADERBOARD`), **Kỷ lục cá nhân** (`GET_RECORDS`), **Lịch sử đấu & chi tiết trận** (`GET_HISTORY`, `GET_RACE_DETAIL`), và **Thống kê hiệu suất** (`GET_PERFORMANCE`).

### Quản trị hệ thống (Admin Portal) & Thực nghiệm mạng
- **Quản lý văn bản thi đấu**: xem danh sách, tạo mới, cập nhật phiên bản văn bản (bất biến theo `version_no`, kiểm tra toàn vẹn `SHA-256` trên file UTF-8 NFC lưu trong `data/texts/`), bật/tắt trạng thái `ACTIVE` / `INACTIVE`.
- **Quản lý tài khoản & thống kê**: xem thống kê toàn hệ thống (`GET_STATS`), khóa / mở khóa tài khoản người chơi (`ACTIVE` / `LOCKED`).
- **Thực nghiệm mạng (`experiments/`)**: đo **TCP RTT & Throughput**, **tỷ lệ thành công UDP Discovery khi mô phỏng mất gói**, và **độ lệch đồng bộ tiến độ (Progress Sync)**.

---

## 2. Thành viên và phân công công việc

| Thành viên | Nhánh Git | PR vào `develop` | Module & Phạm vi phụ trách chính |
|---|---|---|---|
| **Nguyên** | `feature_branch_Nguyen` | `#1`, `#2` | Hạ tầng dự án & Docker Compose; Giao thức **VTRP v1.0** (`common/`); Tầng mạng TCP/UDP Server & Client (`server/network/`, `client/network/`); Lõi điều phối **Single-Writer** (`server/application/`); Xác thực (`REGISTER`, `LOGIN`, `GUEST`, `LOGOUT`, `QUIT`, `PING`/`PONG`); Giao diện Kết nối & Đăng nhập |
| **Hằng** | `feature_branch_Hang` | `#3` | Thiết kế & SQL **PostgreSQL/SQLite** (`database/`); Chuẩn hóa tiếng Việt NFC (`common/text_utils.py`); Nghiệp vụ **Lobby, Room, RaceEngine, ProgressService, ScoringEngine, Scheduler**; Lưu trữ bất đồng bộ (`DbWriter`, `AccountRepository`, `RaceRepository`); Giao diện Sảnh chờ, Phòng, Đường đua `RaceCanvas`, Kết quả, Bảng xếp hạng / Lịch sử / Kỷ lục & `SidebarNav` |
| **Huyền** | `feature_branch_Huyen` | `#4` | Quản lý **Hồ sơ cá nhân & Đổi mật khẩu** (`GET_PROFILE`, `UPDATE_PROFILE`, `CHANGE_PASSWORD`, `client/features/profile/`); Chế độ **Luyện tập đơn Solo Practice** (`PracticeEngine`, bảng `solo_results`, `client/features/practice/`) |
| **My** | `feature_branch_My` | `#5` | Danh sách **Online & Chat thời gian thực** (`LIST_ONLINE`, `ONLINE_UPDATE`, `CHAT_ROOM`, `CHAT_PRIVATE`, `client/features/chat/`); Bộ **Thực nghiệm mạng** (`experiments/`: TCP RTT, UDP Loss, Progress Sync) và báo cáo kết quả |
| **Trang** | `feature_branch_Trang` | `#6` | **Cổng Quản trị Admin** (quản lý văn bản có versioning + SHA-256, quản lý khóa/mở tài khoản, thống kê hệ thống, `client/features/admin/`); **Thống kê hiệu suất người chơi** (`GET_PERFORMANCE`, `client/features/ranking/performance_view.py`) |

> Xem chi tiết danh sách từng file và trách nhiệm kỹ thuật của mỗi thành viên trong mục **Phân công công việc** ở [kiến trúc hệ thống.md](ki%E1%BA%BFn%20tr%C3%BAc%20h%E1%BB%87%20th%E1%BB%91ng.md).

---

## 3. Công nghệ sử dụng (Tech Stack)

- **Ngôn ngữ**: Python `3.12.10` (`.python-version`)
- **Giao tiếp mạng**: Python `socket` (TCP framing theo dòng UTF-8 & UDP Broadcast)
- **Đồng thời (Concurrency)**: `threading`, `queue.Queue`, `threading.Lock`, mô hình **Single-Writer Coordinator**
- **Giao diện Desktop**: `Tkinter`, `ttk`, `Canvas`
- **Cơ sở dữ liệu**: PostgreSQL `18` (Docker Compose) + `psycopg[binary]>=3.2,<4`, `python-dotenv>=1,<2` (kèm bộ SQL tham chiếu cho SQLite)
- **Kiểm thử & Đo lường**: `unittest` (44 file unit test, 12 file integration test), `pytest`, `experiments/`
- **Mạng & Quản lý mã nguồn**: Tailscale / LAN, Git & GitHub

---

## 4. Kiến trúc thư mục tổng quan

```text
ltm15-viettype-race/
├── README.md                  # Tài liệu hướng dẫn sử dụng & tổng quan dự án
├── kiến trúc hệ thống.md      # Tài liệu kiến trúc chi tiết, sơ đồ luồng, cây thư mục & phân công
├── compose.yaml               # Docker Compose chạy PostgreSQL 18 (port 127.0.0.1:5433)
├── requirements.txt           # Dependencies Python (psycopg[binary], python-dotenv)
├── .env.example               # Mẫu biến môi trường cho PostgreSQL
├── .python-version            # Phiên bản Python chuẩn (3.12.10)
├── common/                    # Giao thức VTRP v1.0, commands, enums, error codes, validators, DTOs
├── server/                    # Máy chủ TCP/UDP, Single-Writer Coordinator, Business Services, Persistence & Repositories
├── client/                    # Ứng dụng Desktop Tkinter, ClientSession, Network Workers, Controllers & Views
├── database/                  # Schema & query chuẩn cho PostgreSQL và SQLite + script test SQLite
├── experiments/               # 3 thực nghiệm mạng (TCP RTT, UDP Loss, Progress Sync) & kết quả JSON/CSV
├── tests/                     # 44 file unit test + 12 file integration test
├── data/                      # Dữ liệu cục bộ trên máy chủ (các file văn bản gõ phím .txt không commit)
├── docker/                    # Cấu hình Docker (postgres, pgadmin)
├── docs/                      # Bộ tài liệu thiết kế dự án (SRS, Use Cases, Protocol, Kiến trúc, DB, Workflow, UI/UX)
├── assets/                    # Tài nguyên giao diện (branding, icons, vehicles)
└── tools/                     # Công cụ hỗ trợ cục bộ
```

Chi tiết từng thư mục con và file mã nguồn xem tại **[kiến trúc hệ thống.md](ki%E1%BA%BFn%20tr%C3%BAc%20h%E1%BB%87%20th%E1%BB%91ng.md)**.

---

## 5. Hướng dẫn cài đặt môi trường

### Bước 1: Tạo Python Virtual Environment và cài đặt thư viện

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### Bước 2: Cấu hình biến môi trường `.env`

Sao chép `.env.example` thành `.env` và điền mật khẩu `POSTGRES_PASSWORD`:

```powershell
Copy-Item .env.example .env
```

Nội dung mẫu của `.env`:

```env
POSTGRES_DB=ltm15_viettype_race
POSTGRES_USER=postgres
POSTGRES_PASSWORD=your_password_here
POSTGRES_PORT=5433
```

### Bước 3: Khởi động PostgreSQL bằng Docker Compose

```powershell
docker compose up -d --wait
docker compose ps
```

Các lệnh quản lý container hữu ích:

```powershell
# Dừng PostgreSQL (giữ nguyên dữ liệu)
docker compose stop

# Xem log PostgreSQL
docker compose logs -f postgres
```

> **Lưu ý**: Không chạy `docker compose down -v` nếu không muốn xóa toàn bộ volume dữ liệu database.

### Bước 4: Khởi tạo Schema Database (chạy 1 lần trên DB trống)

Sử dụng **pgAdmin 4** (hoặc `psql` / `docker compose exec`) kết nối vào database `ltm15_viettype_race` trên `127.0.0.1:5433` và thực thi lần lượt 2 file SQL:

1. [`database/postgresql/01_schema_postgresql.sql`](database/postgresql/01_schema_postgresql.sql) — 5 bảng chính (`accounts`, `typing_texts`, `typing_text_versions`, `races`, `race_results`) và view `v_race_scores`.
2. [`database/postgresql/02_solo_optional_postgresql.sql`](database/postgresql/02_solo_optional_postgresql.sql) — bảng `solo_results` cho chế độ luyện tập đơn.

Hoặc chạy nhanh bằng `docker compose exec`:

```powershell
Get-Content database/postgresql/01_schema_postgresql.sql -Raw | docker compose exec -T postgres psql -U postgres -d ltm15_viettype_race
Get-Content database/postgresql/02_solo_optional_postgresql.sql -Raw | docker compose exec -T postgres psql -U postgres -d ltm15_viettype_race
```

---

## 6. Hướng dẫn chạy ứng dụng (Server & Client)

### Chạy Server (Terminal 1)

Chạy đầy đủ tính năng (TCP port `9012`, UDP Discovery port `8012`, cho phép Guest và tài khoản PostgreSQL):

```powershell
.\.venv\Scripts\python.exe -m server --port 9012 --udp-port 8012 --enable-guest --postgres-accounts
```

Các tham số dòng lệnh của Server (định nghĩa trong [`server/config.py`](server/config.py)):

| Tham số | Mặc định | Ý nghĩa |
|---|---|---|
| `--host` | `0.0.0.0` | Địa chỉ IPv4 lắng nghe của Server |
| `--port` | *(bắt buộc)* | Cổng TCP lắng nghe (khuyến nghị `9012` để khớp mặc định Client) |
| `--udp-port` | `None` (tắt) | Cổng UDP Discovery (khuyến nghị `8012`) |
| `--server-name` | `"VietType Race"` | Tên Server quảng bá trong gói UDP `HERE` |
| `--max-client` | `50` | Số kết nối đồng thời tối đa |
| `--loss` | `0.0` | Xác suất mô phỏng mất gói UDP `HERE` (`0.0`–`1.0`, dùng cho thử nghiệm) |
| `--enable-guest` | `False` | Bật đàm phán `HELLO` và cho phép đăng nhập `GUEST` |
| `--postgres-accounts` | `False` | Bật đăng ký/đăng nhập/lưu trận đấu/quản trị qua PostgreSQL |

### Chạy Client (Terminal 2, 3, ...)

Mở một hoặc nhiều cửa sổ Client để test đua nhiều người, chat hoặc Admin:

```powershell
.\.venv\Scripts\python.exe -m client
```

- Khi mở giao diện Kết nối:
  - Test trên cùng máy: nhập `127.0.0.1` cổng `9012` hoặc bấm **Tìm máy chủ LAN** (UDP port `8012`).
  - Test nhiều máy qua mạng LAN / Tailscale: đảm bảo tường lửa (Windows Firewall) mở TCP `9012` (và UDP `8012` nếu dùng quét LAN), sau đó nhập IP LAN hoặc IP Tailscale (`100.x.x.x`) của máy chạy Server.

---

## 7. Kiểm thử & Thực nghiệm mạng

### Chạy Unit Tests và Integration Tests

```powershell
# Chạy toàn bộ 44 bộ unit test
.\.venv\Scripts\python.exe -m unittest discover -s tests/unit

# Chạy toàn bộ 12 bộ integration test
.\.venv\Scripts\python.exe -m unittest discover -s tests/integration

# Chạy toàn bộ suite
.\.venv\Scripts\python.exe -m unittest discover -s tests

# Kiểm thử schema & query SQLite cục bộ
.\.venv\Scripts\python.exe database/test_sqlite.py
```

### Chạy Thực nghiệm Mạng

```powershell
.\.venv\Scripts\python.exe -m experiments.run_all
```

Kết quả đo đạc tự động được xuất ra [`experiments/results/latest_summary.json`](experiments/results/latest_summary.json) và [`experiments/results/tcp_rtt_summary.csv`](experiments/results/tcp_rtt_summary.csv).

---

## 8. Quy trình Git Workflow & Quy định dự án

- `main`: Nhánh ổn định (production/demo).
- `develop`: Nhánh tích hợp chính.
- `feature_branch_<Ten>`: Nhánh phát triển riêng của từng thành viên, kiểm thử xong tạo Pull Request vào `develop`.
- **Quy định**:
  - Tuyệt đối không commit `.env`, `.venv/`, `.vscode/`, `__pycache__/` hoặc `data/texts/*.txt`.
  - Không tự ý phá vỡ hợp đồng giao thức VTRP v1.0 trong `common/`.
  - Mọi thay đổi đều phải qua kiểm thử (`tests/unit`, `tests/integration`) trước khi merge.

---

## 9. Trạng thái dự án

- Đã hoàn thiện đầy đủ toàn bộ các nhánh chức năng (`Nguyen`, `Hang`, `Huyen`, `My`, `Trang`) và tích hợp hoàn chỉnh vào `develop` và `main`.
- Đã hoàn thiện schema & repository PostgreSQL 18 chạy qua Docker Compose.
- Đã kiểm thử tự động thành công toàn bộ 484 unit test cùng các bộ integration test và bộ thực nghiệm mạng.
