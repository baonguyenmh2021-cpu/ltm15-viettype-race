# LTM15 — VietType Race

Ứng dụng **đua gõ phím tiếng Việt nhiều người chơi qua mạng LAN / VPN (Tailscale)** — Đồ án môn **Lập trình mạng (LTM15)**.

Hệ thống xây dựng theo mô hình **Client–Server** sử dụng **TCP Socket** (giao thức tự định nghĩa **VTRP v1.0**) kết hợp **UDP Broadcast** để tự động tìm kiếm máy chủ trong mạng LAN, đồng bộ tiến độ thời gian thực qua **Single-Writer Coordinator** và lưu trữ bền vững mặc định bằng **SQLite3** (100% thư viện chuẩn Python ≥ 3.12, kèm tùy chọn mở rộng **PostgreSQL 18** qua Docker Compose).

> Tài liệu chi tiết về thiết kế tổng thể, luồng xử lý đa luồng, giao thức VTRP, **kiến trúc thư mục chi tiết** và **bảng phân công công việc của 5 thành viên** được trình bày tại: **[kiến trúc hệ thống.md](kiến%20trúc%20hệ%20thống.md)**. Báo cáo đồ án đầy đủ xem tại **[bao_cao_nhap.md](bao_cao_nhap.md)** và bản PDF xuất sẵn tại **[Nhom15_BaoCao_LTM15.pdf](docs/11-report/Nhom15_BaoCao_LTM15.pdf)**.

---

## 1. Tính năng chính đã hoàn thiện

### Kết nối, Xác thực & Giao diện đa chủ đề
- Tự động tìm kiếm Server trong mạng LAN bằng **UDP Broadcast** (`DISCOVER` → `HERE`) có cơ chế thử lại (`3` lần retry) hoặc kết nối thủ công qua IP/Port (hỗ trợ cả mạng LAN nội bộ và VPN **Tailscale**).
- Hỗ trợ 3 vai trò người dùng: **GUEST** (chơi nhanh không cần tài khoản), **PLAYER** (đăng ký / đăng nhập PostgreSQL với băm mật khẩu `PBKDF2-HMAC-SHA256` có muối), và **ADMIN** (quản trị hệ thống).
- Cơ chế Heartbeat (`PING` / `PONG` mỗi 10 giây, timeout 30 giây), kiểm soát **58 mã lỗi `ErrorCode`** và thoát phiên an toàn (`LOGOUT`, `QUIT`).
- **Chuyển đổi 4 chủ đề giao diện trực tiếp (Multi-Theme UI)**: `Sáng (Mặc định)`, `Tối (Dark Mode)`, `Xanh Đêm (Ocean)` và `Tím Neon (Violet)` qua menu **Giao diện:** trên thanh tiêu đề, tự động lưu lựa chọn cục bộ vào `data/ui_theme.json`.

### Sảnh chờ, Phòng đua & Đua gõ tiếng Việt thời gian thực
- Tạo phòng **PUBLIC** hoặc **PRIVATE** (có mật khẩu), tìm kiếm/làm mới danh sách phòng, thiết lập độ khó văn bản (`EASY` 50–100 ký tự, `MEDIUM` 101–250 ký tự, `HARD` 251–500 ký tự).
- Điều phối trạng thái sẵn sàng (`READY` / `UNREADY`), đếm ngược `3..2..1..GO!`, tự động bắt đầu sau 30 giây chờ khi đủ từ 2 người trở lên.
- Chuẩn hóa tiếng Việt **Unicode NFC** ở cả Client và Server, kết hợp thuật toán **ghép từ DP theo ranh giới từ (`_align_word_sequences`) + căn chỉnh ký tự trong từng cặp từ** ([`common/text_utils.py`](common/text_utils.py)) giúp gõ sai/thiếu/dư chữ, dư dấu cách liên tiếp, hay **lỡ quên/bấm dư 1 dấu cách giữa/trong từ** không làm trượt dây chuyền các từ phía sau.
- Giới hạn tần suất gửi tiến độ phía Client (`ProgressLimiter` tối đa 5 `PROGRESS`/giây) và gom broadcast trạng thái đường đua từ Server mỗi **200 ms** (`RACE` snapshot) hiển thị trên `RaceCanvas` (tự thu gọn & có thanh cuộn dọc mượt khi phòng có `4–8` người chơi).
- Cho phép nộp bài khi gõ tới và hoàn tất từ cuối cùng (chặn `INVALID_FINISH_LENGTH` khi rỗng, thiếu từ/thiếu quá nhiều, dư từ hoặc vượt giới hạn độ dài an toàn), tính **WPM** theo đồng hồ `time.monotonic_ns()` của Server, tính **Accuracy** theo `max(total_chars, len(typed_nfc))`, và trả về **thống kê các ký tự hay gõ sai** (`mistakes`) hiển thị ngay khi về đích, ghi nhận **DNF** khi mất kết nối / rời phòng / quá giờ (`180s`) và lưu kết quả bất đồng bộ qua `DbWriter`.

### Luyện tập đơn, Ghost Racer, Chat & Hồ sơ cá nhân
- **Luyện tập đơn (Solo Practice) kèm Ghost Racer & Thống kê phím sai**: luyện gõ độc lập theo độ khó, lưu lịch sử vào bảng `solo_results` (cho `PLAYER`), bật/tắt **Đua với bóng ma (*Ghost Racer*)** so tốc độ trực tiếp trên đường đua 2 làn từ kỷ lục cá nhân tốt nhất (PostgreSQL `solo_results` + cache RAM dự phòng cho Guest/offline-DB), đồng thời thống kê và cộng dồn **các ký tự hay gõ sai** theo từng lượt và cả phiên luyện tập.
- **Trực tuyến & Chat toàn diện**: xem danh sách người chơi online (`LIST_ONLINE`, push `ONLINE_UPDATE`), **Kênh chat chung (Global Chat)** toàn server (`CHAT_GLOBAL` / `GLOBAL_MESSAGE` mở mặc định), **Chat riêng 1-1** (`CHAT_PRIVATE` / `PRIVATE_MESSAGE`) kèm badge đếm tin chưa đọc, và **Chat trong phòng** (`CHAT_ROOM` / `CHAT_MESSAGE`).
- **Hồ sơ & Thành tích**: cập nhật tên hiển thị (`UPDATE_PROFILE`), đổi mật khẩu (`CHANGE_PASSWORD`), xem **Bảng xếp hạng tuần** (`GET_LEADERBOARD`), **Kỷ lục cá nhân** (`GET_RECORDS`), **Lịch sử đấu & chi tiết trận** (`GET_HISTORY`, `GET_RACE_DETAIL`), và **Thống kê hiệu suất** (`GET_PERFORMANCE`).

### Quản trị hệ thống (Admin Portal) & Thực nghiệm mạng
- **Quản lý văn bản thi đấu**: xem danh sách, tạo mới, cập nhật phiên bản văn bản (bất biến theo `version_no`, kiểm tra toàn vẹn `SHA-256` trên file UTF-8 NFC lưu trong `data/texts/`), bật/tắt trạng thái `ACTIVE` / `INACTIVE`.
- **Quản lý tài khoản & thống kê**: xem thống kê toàn hệ thống (`GET_STATS`), khóa / mở khóa tài khoản người chơi (`ACTIVE` / `LOCKED`).
- **Thực nghiệm & mô phỏng mạng (`experiments/` & `--loss`)**: đo **TCP RTT & Throughput**, **tỷ lệ thành công UDP Discovery khi mô phỏng mất gói (`--loss`)**, và **độ lệch đồng bộ tiến độ (`PROGRESS -> RACE`)**.

---

## 2. Thành viên và phân công công việc

| Thành viên | Nhánh Git | PR vào `develop` | Module & Phạm vi phụ trách chính |
|---|---|---|---|
| **Nguyên** | `feature_branch_Nguyen` | `#1`, `#2` | Hạ tầng dự án & Docker Compose; Giao thức **VTRP v1.0** (`common/`); Tầng mạng TCP/UDP Server & Client (`server/network/`, `client/network/`); Lõi điều phối **Single-Writer** (`server/application/`); Xác thực (`REGISTER`, `LOGIN`, `GUEST`, `LOGOUT`, `QUIT`, `PING`/`PONG`); Giao diện Kết nối & Đăng nhập |
| **Hằng** | `feature_branch_Hang` | `#3` | Thiết kế & SQL **PostgreSQL/SQLite** (`database/`); Chuẩn hóa tiếng Việt NFC (`common/text_utils.py`); Nghiệp vụ **Lobby, Room, RaceEngine, ProgressService, ScoringEngine, Scheduler**; Lưu trữ bất đồng bộ (`DbWriter`, `AccountRepository`, `RaceRepository`); Giao diện Sảnh chờ, Phòng, Đường đua `RaceCanvas`, Kết quả, Bảng xếp hạng / Lịch sử / Kỷ lục & `SidebarNav` |
| **Huyền** | `feature_branch_Huyen` | `#4` | Quản lý **Hồ sơ cá nhân & Đổi mật khẩu** (`GET_PROFILE`, `UPDATE_PROFILE`, `CHANGE_PASSWORD`, `client/features/profile/`); Chế độ **Luyện tập đơn Solo Practice** (`PracticeEngine`, bảng `solo_results`, `client/features/practice/`) |
| **My** | `feature_branch_My` | `#5` | Danh sách **Online & Chat thời gian thực** (`LIST_ONLINE`, `ONLINE_UPDATE`, `CHAT_ROOM`, `CHAT_PRIVATE`, `client/features/chat/`); Bộ **Thực nghiệm mạng** (`experiments/`: TCP RTT, UDP Loss, Progress Sync) và báo cáo kết quả |
| **Trang** | `feature_branch_Trang` | `#6` | **Cổng Quản trị Admin** (quản lý văn bản có versioning + SHA-256, quản lý khóa/mở tài khoản, thống kê hệ thống, `client/features/admin/`); **Thống kê hiệu suất người chơi** (`GET_PERFORMANCE`, `client/features/ranking/performance_view.py`) |

> Chi tiết danh sách từng file, trách nhiệm kỹ thuật và các nâng cấp mở rộng sau tích hợp (Multi-Theme UI, so khớp gõ phím neo theo từ, Chat chung `CHAT_GLOBAL`, Thống kê phím sai & Ghost Racer) xem tại **[kiến trúc hệ thống.md](kiến%20trúc%20hệ%20thống.md)** và **[bao_cao_nhap.md](bao_cao_nhap.md)**.

---

## 3. Công nghệ sử dụng (Tech Stack)

- **Ngôn ngữ**: Python `3.12.10` (`.python-version`)
- **Giao tiếp mạng**: Python `socket` (TCP framing theo dòng UTF-8 & UDP Broadcast)
- **Đồng thời (Concurrency)**: `threading`, `queue.Queue`, mô hình **Single-Writer Coordinator**
- **Giao diện Desktop**: `Tkinter`, `ttk`, `Canvas`
- **Cơ sở dữ liệu**: Mặc định **SQLite3** chuẩn (`sqlite3 >= 3.37` `STRICT`, lưu tại `data/db/viettype.db` — không cần thư viện ngoài); tùy chọn mở rộng **PostgreSQL 18** (Docker Compose + `psycopg[binary]>=3.2,<4`, `python-dotenv>=1,<2` qua cờ `--postgres-accounts`)
- **Kiểm thử & Đo lường**: `unittest` (47 file unit test, 13 file integration test), bộ kiểm thử black-box 17 ca (`tests/blackbox_suite.py`), `experiments/`
- **Mạng & Quản lý mã nguồn**: Tailscale / LAN, Git & GitHub

---

## 4. Kiến trúc hệ thống & Thư mục tổng quan

```mermaid
flowchart LR
    C["Desktop Client (Tkinter, 4 Themes)"] <-->|"VTRP TCP 9012 / UDP 8012"| S["Server Single-Writer Coordinator"]
    S <-->|"BackgroundWorkerPool & DbWriter"| DB[("SQLite3 / PostgreSQL 18 + data/texts/")]
    C --> Share["Gói dùng chung (common/ - NFC & VTRP)"]
    S --> Share
```

```text
ltm15-viettype-race/
├── README.md                  # Tài liệu hướng dẫn cài đặt, kết nối LAN/Tailscale, kiểm thử & mô phỏng mạng
├── kiến trúc hệ thống.md      # Tài liệu kiến trúc chi tiết, sơ đồ luồng, cây thư mục & phân công
├── bao_cao_nhap.md            # Bản nháp báo cáo đồ án chuẩn cấu trúc nộp PDF (<= 25 trang)
├── compose.yaml               # Docker Compose chạy PostgreSQL 18 (port 127.0.0.1:5433)
├── requirements.txt           # Dependencies Python (psycopg[binary], python-dotenv)
├── .env.example               # Mẫu biến môi trường cho PostgreSQL
├── .python-version            # Phiên bản Python chuẩn (3.12.10)
├── common/                    # Giao thức VTRP v1.0 (43 lệnh Client, 23 ServerMessage, 58 ErrorCode), so khớp NFC neo từ
├── server/                    # Máy chủ TCP/UDP, Single-Writer Coordinator, Business Services, Persistence & Repositories
├── client/                    # Ứng dụng Desktop Tkinter (4 theme màu), ClientSession, Workers, Controllers & Views
├── database/                  # Schema & query chuẩn cho PostgreSQL và SQLite + script test SQLite
├── experiments/               # 3 thực nghiệm mạng (TCP RTT, UDP Loss, Progress Sync) & kết quả JSON/CSV
├── tests/                     # 47 file unit test (508 ca) + 13 file integration test (96 ca) + blackbox_suite.py (17 ca)
├── data/                      # Dữ liệu cục bộ runtime (văn bản .txt của Admin, ui_theme.json — không commit)
├── docker/                    # Cấu hình Docker (postgres, pgadmin)
├── docs/                      # Bộ tài liệu thiết kế dự án (đề bài gốc, SRS, Use Cases, Protocol, Kiến trúc, DB, Workflow, UI/UX)
├── assets/                    # Tài nguyên giao diện (branding, icons, vehicles)
└── tools/                     # Công cụ hỗ trợ cục bộ
```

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

> Đảm bảo **Docker Desktop** đang chạy trước khi thực hiện lệnh bên dưới.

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

Chạy bằng **100% thư viện chuẩn Python 3.12 (SQLite3 mặc định tại `data/db/viettype.db` — không cần Docker/PostgreSQL)**:

```powershell
.\.venv\Scripts\python.exe -m server --port 9012 --udp-port 8012 --enable-guest
```

Chạy với **PostgreSQL 18 mở rộng (Docker Compose)** — yêu cầu đã cài `requirements.txt` và chạy `docker compose up -d`:

```powershell
.\.venv\Scripts\python.exe -m server --port 9012 --udp-port 8012 --enable-guest --postgres-accounts
```

*(Tùy chọn chạy chỉ trên RAM không lưu file DB: thêm cờ `--no-db` cùng `--enable-guest`.)*

Các tham số dòng lệnh của Server (định nghĩa trong [`server/config.py`](server/config.py)):

| Tham số | Mặc định | Ý nghĩa |
|---|---|---|
| `--host` | `0.0.0.0` | Địa chỉ IPv4 lắng nghe của Server |
| `--port` | *(bắt buộc)* | Cổng TCP lắng nghe (khuyến nghị `9012` để khớp mặc định Client) |
| `--udp-port` | `None` (tắt) | Cổng UDP Discovery (khuyến nghị `8012`) |
| `--server-name` | `"VietType Race"` | Tên Server quảng bá trong gói UDP `HERE` |
| `--max-client` | `50` | Số kết nối đồng thời tối đa |
| `--loss` | `0.0` | Xác suất mô phỏng mất gói UDP `HERE` (`0.0`–`1.0`, dùng cho thử nghiệm) |
| `--enable-guest` | `False` | Bật đàm phán `HELLO`, cho phép `GUEST` và tự bật SQLite3 mặc định (nếu không tắt bằng `--no-db`) |
| `--sqlite-accounts` | `False` | Bật lưu trữ SQLite3 mặc định không mở đăng nhập `GUEST` |
| `--sqlite-db` | `data/db/viettype.db` | Đường dẫn tệp cơ sở dữ liệu SQLite3 |
| `--no-db` | `False` | Chạy chế độ bộ nhớ RAM không ghi cơ sở dữ liệu |
| `--postgres-accounts` | `False` | Chuyển lưu trữ sang PostgreSQL 18 (thay cho SQLite3 mặc định) |

### Chạy Client (Terminal 2, 3, ...)

```powershell
# Mở giao diện Client (mặc định 127.0.0.1:9012, UDP 8012)
.\.venv\Scripts\python.exe -m client

# Mở giao diện Client điền sẵn địa chỉ/cổng tùy chọn
.\.venv\Scripts\python.exe -m client --host 100.x.x.x --port 9012 --udp-port 8012

# Kiểm tra kết nối mạng headless không cần màn hình (--selftest)
.\.venv\Scripts\python.exe -m client --selftest --host 127.0.0.1 --port 9012
```

- Tham số dòng lệnh của Client: `--host` (mặc định `127.0.0.1`), `--port` (mặc định `9012`), `--udp-port` (mặc định `8012`), `--selftest` (chạy `HELLO` + `GUEST` + `LIST_ROOMS` không mở Tkinter).
- Test trên cùng máy hoặc cùng mạng LAN vật lý: nhập `127.0.0.1` cổng `9012` hoặc bấm **Tìm máy chủ LAN** (UDP port `8012`).
- Test nhiều máy từ xa qua **Tailscale**: xem ngay mục 7 bên dưới.

---

## 7. Kiểm tra & kết nối nhiều máy qua Tailscale (LAN ảo)

Khi demo hoặc chơi giữa 2–3 máy khác mạng Wi-Fi/nhà riêng, các máy cài **Tailscale** và đăng nhập cùng một Tailnet (hoặc đã share node cho nhau). Do Tailscale là mạng VPN Layer-3 (không truyền gói UDP Broadcast `255.255.255.255` của LAN), Client kết nối tới Server bằng **địa chỉ IP Tailscale (`100.x.x.x`)**.

### Bước 1: Kiểm tra trạng thái Tailscale và lấy IP của máy Server

Chạy trên **máy Server** (và kiểm tra tương tự trên các máy Client):

```powershell
# Kiểm tra danh sách máy đang online trong Tailnet và kết nối (direct / DERP relay)
tailscale status

# Lấy địa chỉ IPv4 Tailscale (dạng 100.x.x.x) của máy hiện tại
tailscale ip -4
```

### Bước 2: Mở tường lửa Windows Firewall trên máy Server *(nếu Client kết nối bị Timeout/Refused)*

Chạy PowerShell bằng quyền **Administrator** trên máy Server:

```powershell
New-NetFirewallRule -DisplayName "VietTypeRace TCP 9012" -Direction Inbound -Protocol TCP -LocalPort 9012 -Action Allow
New-NetFirewallRule -DisplayName "VietTypeRace UDP 8012" -Direction Inbound -Protocol UDP -LocalPort 8012 -Action Allow
```

### Bước 3: Kiểm tra thông mạng & cổng TCP từ máy Client sang Server

Trên **máy Client**, thay `<TAILSCALE_IP_SERVER>` bằng IP `100.x.x.x` lấy ở Bước 1:

```powershell
# 1. Đo ping đường truyền Tailscale (kiểm tra direct hay qua relay và độ trễ RTT)
tailscale ping <TAILSCALE_IP_SERVER>

# 2. Kiểm tra cổng TCP 9012 của Server đã thông chưa (TcpTestSucceeded : True là đạt)
Test-NetConnection -ComputerName <TAILSCALE_IP_SERVER> -Port 9012
```

Sau khi `TcpTestSucceeded : True`, mở Client (`.\.venv\Scripts\python.exe -m client`), nhập `<TAILSCALE_IP_SERVER>` và cổng `9012` rồi bấm **Kết nối**.

---

## 8. Kiểm thử & Mô phỏng mạng (`tests/` & `experiments/`)

### Chạy Bộ Kiểm thử Tự động (Unit & Integration Tests)

```powershell
# Chạy bộ kiểm thử black-box một lệnh vào Server đang chạy (17 ca Đạt/SAI, có timeout mọi lần đọc)
.\.venv\Scripts\python.exe -m tests.blackbox_suite --host 127.0.0.1 --port 9012

# Chạy toàn bộ 47 bộ unit test (508 ca)
.\.venv\Scripts\python.exe -m unittest discover -s tests/unit

# Chạy toàn bộ 13 bộ integration test (96 ca; 84 ca non-DB Đạt 100%, 12 ca Postgres tự skip nếu chưa đặt LTM15_TEST_POSTGRES_DSN)
.\.venv\Scripts\python.exe -m unittest discover -s tests/integration

# Chạy toàn bộ suite
.\.venv\Scripts\python.exe -m unittest discover -s tests

# Kiểm thử schema & query SQLite cục bộ
.\.venv\Scripts\python.exe database/test_sqlite.py
```

### Lệnh Mô phỏng Mạng & Thực nghiệm Đo lường

1. **Mô phỏng mất gói UDP trực tiếp trên Server thật (tham số `--loss`)**

   Khởi chạy Server với xác suất rơi gói UDP `HERE` giả lập (ví dụ `25%` = `0.25` hoặc `50%` = `0.5`) để kiểm chứng cơ chế thử lại `DISCOVER → HERE` của Client:

   ```powershell
   # Giả lập mất 25% gói UDP discovery trên Server
   .\.venv\Scripts\python.exe -m server --port 9012 --udp-port 8012 --enable-guest --loss 0.25
   ```

2. **Chạy trọn bộ 3 thực nghiệm mô phỏng mạng tự động (`experiments/run_all.py`)**

   ```powershell
   .\.venv\Scripts\python.exe -m experiments.run_all
   ```

   Xuất kết quả tự động ra [`experiments/results/latest_summary.json`](experiments/results/latest_summary.json) và [`experiments/results/tcp_rtt_summary.csv`](experiments/results/tcp_rtt_summary.csv).

3. **Chạy lẻ từng bài mô phỏng với thông số tùy chỉnh (ví dụ `--loss 0.2`, 8 client TCP hoặc chu kỳ sync `200 ms`)**

   ```powershell
   # Mô phỏng mất 20% gói UDP Discovery qua 10 lần thử
   .\.venv\Scripts\python.exe -c "import json; from experiments.udp_loss_experiment import run_udp_loss_experiment; print(json.dumps(run_udp_loss_experiment(loss_rate=0.2, trials=10).to_dict(), indent=2))"

   # Đo TCP RTT & Throughput với 8 client đồng thời (20 request/client)
   .\.venv\Scripts\python.exe -c "import json; from experiments.tcp_rtt_benchmark import run_tcp_rtt_benchmark; print(json.dumps(run_tcp_rtt_benchmark(clients=8, requests_per_client=20).to_dict(), indent=2))"

   # Đo đồng bộ tiến độ PROGRESS -> RACE + độ lệch GO với 8 người chơi ở chu kỳ 200 ms
   .\.venv\Scripts\python.exe -c "import json; from experiments.progress_sync_benchmark import run_progress_sync_benchmark; print(json.dumps(run_progress_sync_benchmark(interval_ms=200, players=8).to_dict(), indent=2))"
   ```

---

## 9. Quy trình Git Workflow & Trạng thái dự án

- `main`: Nhánh gốc ổn định — đã hợp nhất đầy đủ 6 PR từ `develop` và **PR `#8` (`57713e7`)** bao gồm toàn bộ các nâng cấp sau tích hợp (`feat/word-aligned-typing`, `feat/global-chat`, `feat/weak-keys-and-ghost`). Thành viên chỉ cần chạy `git checkout main` và `git pull origin main` để lấy bản mới nhất.
- `develop`: Nhánh tích hợp chính của 5 nhánh thành viên (`feature_branch_Nguyen`, `Hang`, `Huyen`, `My`, `Trang`).
- Các nhánh tính năng bổ sung đã phát triển & hợp nhất vào `main`:
  - `feat/word-aligned-typing` (`1ea484a`): Nâng cấp so khớp gõ phím tiếng Việt neo theo từ & công thức Accuracy công bằng.
  - `feat/global-chat` (`741673f`): Bổ sung Kênh chat chung (`CHAT_GLOBAL` / `GLOBAL_MESSAGE`) kèm thông báo tin chưa đọc, hoàn thiện tài liệu Tailscale/mô phỏng mạng và bản nháp báo cáo.
  - `feat/weak-keys-and-ghost` (`c08ca2a` → PR `#8` `57713e7`): Bổ sung **Thống kê phím hay gõ sai** (`extract_char_mistakes`), **Đua với bóng ma (*Ghost Racer*)** trong Luyện tập cá nhân, **ghép từ DP chống thiếu/dư dấu cách giữa từ**, và **tối ưu đường đua `RaceCanvas` + khung nhập liệu cho phòng 4–8 người**.
  - `fix/review-gaps` (đã merge vào `main` tại PR `#9` `5a5c6fd`): Nâng cấp đa observer cho `ClientSession` (`LobbyController`, `PracticeController`, `ChatController`), thêm CLI `--host`/`--port`/`--udp-port`/`--selftest` cho Client, integration test 2 người về đích đồng thời (`threading.Barrier(2)`), và mở rộng `experiments/` đo 8 người chơi + độ lệch `GO` (`go_skew_ms`) + `environment`.
  - `feat/sqlite-blackbox-report`: Bổ sung lưu trữ **SQLite3 mặc định (`data/db/viettype.db`)** dùng 100% thư viện chuẩn Python, giữ nguyên tùy chọn `--postgres-accounts`, tạo bộ kiểm thử black-box 1 lệnh 17 ca (`tests/blackbox_suite.py`), chụp 6 ảnh UI thực tế và xuất bản báo cáo PDF (`docs/11-report/Nhom15_BaoCao_LTM15.pdf`).
- **Quy định**: Không commit `.env`, `.venv/`, `.vscode/`, `__pycache__/`, `data/texts/*.txt`, `data/db/`, `data/ui_theme.json`; mọi thay đổi giao thức/lõi phải vượt qua toàn bộ bộ test trước khi merge.
