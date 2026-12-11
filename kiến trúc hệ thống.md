# Kiến trúc Hệ thống — LTM15 VietType Race

Tài liệu này mô tả chi tiết **kiến trúc kỹ thuật tổng thể**, **giao thức mạng VTRP v1.0**, **mô hình đa luồng Single-Writer trên Server**, **kiến trúc Desktop Client**, **thiết kế cơ sở dữ liệu**, **cấu trúc thư mục đầy đủ**, và **bảng phân công công việc thực tế của 5 thành viên** trong dự án **LTM15 — VietType Race**.

---

## 1. Tổng quan Kiến trúc Hệ thống

**VietType Race** là ứng dụng đua gõ phím tiếng Việt nhiều người chơi theo thời gian thực qua mạng LAN / VPN (Tailscale), thiết kế theo mô hình **Client–Server tập trung** nhằm đảm bảo tính công bằng, nhất quán trạng thái phòng đua và khả năng chịu tải khi nhiều Client gửi tiến độ đồng thời.

```mermaid
flowchart TB
    subgraph Clients["DESKTOP CLIENTS (Tkinter UI)"]
        UI["UI Main Thread (4 Chủ đề màu, Views)"]
        PL["ProgressLimiter (Tối đa 5 gói/giây)"]
        CS["ClientSession + RequestTracker"]
        CW["SendWorker / ReceiveWorker / UDPDiscoveryClient"]
        UI --> PL --> CS
        UI <--> CS
        CS <--> CW
    end

    subgraph ServerNet["TẦNG MẠNG SERVER"]
        UDP["UDPDiscoveryServer (UDP 8012)"]
        TCP["TCPServer + ConnectionManager (TCP 9012)"]
        RW["ReceiveWorker"]
        SW["SendWorker"]
        TCP --> RW
        SW --> TCP
    end

    subgraph ServerCore["ĐIỀU PHỐI & NGHIỆP VỤ (Single-Writer)"]
        EA["EventAdmission (Hàng đợi FIFO)"]
        Coord["ApplicationCoordinator (1 Luồng Duy Nhất)"]
        Biz["Business Services (Lobby, Room, Race, Practice, Progress, Scoring)"]
        EP["EventPublisher (Cô lập Client chậm)"]
        EA --> Coord
        Coord <--> Biz
        Coord --> EP
    end

    subgraph AsyncLayer["TÁC VỤ NỀN & LƯU TRỮ BỀN VỮNG"]
        WP["BackgroundWorkerPool (Auth, Query, Ghost)"]
        DW["DbWriter (Lưu tuần tự)"]
        Repo["AccountRepository / RaceRepository"]
        DB[("PostgreSQL 18 + data/texts")]
        WP --> Repo
        DW --> Repo
        Repo <--> DB
    end

    CW -- "UDP DISCOVER / HERE" --> UDP
    CW -- "TCP UTF-8 VTRP" --> RW
    SW -- "TCP OK / ERR / Broadcast" --> CW
    RW --> EA
    EP --> SW
    Coord -- "Gửi Async Job" --> WP
    WP -- "WORKER_COMPLETED" --> EA
    Coord -- "Lưu Race / Solo" --> DW
    DW -- "PERSISTENCE_COMPLETED" --> EA
```

### Nguyên tắc kiến trúc cốt lõi
1. **Single-Writer Coordinator trên Server**: Toàn bộ trạng thái bộ nhớ của Server (`SessionRegistry`, `RoomRegistry`, `RaceEngine`, `PracticeEngine`, `ProgressService`) chỉ được đọc/ghi tuần tự trên **1 luồng duy nhất** (`ApplicationCoordinator`), loại bỏ hoàn toàn race condition giữa các người chơi trong cùng một phòng.
2. **Tách biệt I/O chậm khỏi Coordinator**: Mọi thao tác chậm như băm mật khẩu `PBKDF2`, đọc/ghi PostgreSQL, đọc/ghi file văn bản đều được đẩy sang `BackgroundWorkerPool` hoặc `DbWriter` chạy bất đồng bộ rồi trả kết quả về `EventAdmission` dưới dạng sự kiện nội bộ.
3. **Cô lập Client chậm (`Slow-Client Isolation`)**: Mỗi kết nối có hàng đợi gửi giới hạn kích thước; nếu một Client nghẽn mạng làm đầy hàng đợi, `EventPublisher` và `Connection` xử lý cô lập / ngắt kết nối Client đó mà không làm chậm đường đua của người chơi khác.
4. **Tính công bằng theo đồng hồ Server**: Thời gian hoàn thành (`duration_ns`) được đo hoàn toàn bằng `time.monotonic_ns()` trên Server, không phụ thuộc đồng hồ máy Client.

---

## 2. Giao thức VTRP v1.0 (VietType Race Protocol)

Định nghĩa thống nhất tại gói [`common/`](common/):

### 2.1. Định dạng khung truyền (Wire Format)
- **TCP Transport**: Stream hướng dòng phân cách bằng `\n` (`FRAME_DELIMITER = b"\n"`), mã hóa `UTF-8`, giới hạn khung tối đa `16,384 bytes` (`MAX_TCP_FRAME_BYTES`).
- **Cấu trúc bản tin**:
  ```text
  <COMMAND>|<JSON_PAYLOAD>\n
  ```
  - Bản tin `ERR` từ Server có thêm mã lỗi 3 chữ số:
    ```text
    ERR|<CODE>|<JSON_PAYLOAD>\n
    ```
  - Hỗ trợ `strict JSON` (kiểm soát độ sâu lồng tối đa `MAX_JSON_DEPTH = 32`, không cho phép `NaN`/`Infinity`).
- **UDP Discovery**: Datagram tối đa `1,024 bytes` (`MAX_UDP_DATAGRAM_BYTES`), bản tin `DISCOVER` (Client broadcast) và `HERE` (Server phản hồi `server_name`, `tcp_port`, `version`, `nonce`). Timeout mặc định `2.0s`, tối đa `3` lần retry (`4` lần gửi).

### 2.2. Danh mục lệnh & sự kiện (`common/commands.py`)

| Nhóm | Client -> Server (`ClientCommand` — 43 lệnh) | Server -> Client (`ServerMessage` — 23 thông điệp) |
|---|---|---|
| **Phản hồi cơ bản** | *(Mọi request trừ `PROGRESS`, `PONG` đều yêu cầu `req_id`)* | `OK`, `ERR` |
| **Kết nối & Xác thực** | `HELLO`, `REGISTER`, `LOGIN`, `GUEST`, `LOGOUT`, `QUIT`, `PONG` | `PING`, `SESSION_ENDED`, `SERVER_SHUTDOWN` |
| **Hồ sơ & Sảnh chờ** | `GET_PROFILE`, `UPDATE_PROFILE`, `CHANGE_PASSWORD`, `LIST_ONLINE`, `LIST_ROOMS` | `ONLINE_UPDATE`, `ROOM_LIST_CHANGED` |
| **Quản lý phòng** | `CREATE`, `JOIN`, `LEAVE`, `GET_ROOM`, `SET_DIFFICULTY`, `READY`, `UNREADY`, `REPLAY` | `ROOM_UPDATE`, `MEMBER_EVENT` |
| **Đua nhiều người** | `PROGRESS` *(one-way)*, `FINISH`, `GET_RESULT` | `TEXT`, `COUNTDOWN`, `GO`, `RACE`, `RESULT`, `RACE_CANCELLED`, `SAVE_STATUS` |
| **Giao tiếp** | `CHAT_ROOM`, `CHAT_PRIVATE`, `CHAT_GLOBAL` | `CHAT_MESSAGE`, `PRIVATE_MESSAGE`, `GLOBAL_MESSAGE` |
| **Lịch sử & Xếp hạng** | `GET_HISTORY`, `GET_RACE_DETAIL`, `GET_RECORDS`, `GET_LEADERBOARD`, `GET_PERFORMANCE` | *(Trả về trong payload của `OK`)* |
| **Quản trị Admin** | `LIST_TEXTS`, `GET_TEXT`, `ADD_TEXT`, `UPDATE_TEXT`, `SET_TEXT_STATUS`, `GET_STATS`, `LIST_ACCOUNTS`, `SET_ACCOUNT_STATUS` | *(Trả về trong payload của `OK`)* |
| **Luyện tập đơn** | `PRACTICE_START`, `PRACTICE_FINISH`, `PRACTICE_CANCEL`, `GET_PRACTICE_HISTORY` | `PRACTICE_TEXT`, `PRACTICE_COUNTDOWN`, `PRACTICE_GO`, `PRACTICE_TIMEOUT` |

### 2.3. Hệ thống 58 mã lỗi chuẩn (`common/error_codes.py`)
- `001–010`: Lỗi giao thức & mạng (`INVALID_MESSAGE`, `UNKNOWN_COMMAND`, `INVALID_STATE`, `INVALID_ARGUMENT`, `MESSAGE_TOO_LARGE`, `INVALID_UTF8`, `VERSION_MISMATCH`, `SERVER_FULL`, `INTERNAL_ERROR`, `FEATURE_DISABLED`).
- `101–108`: Lỗi xác thực & phiên (`UNAUTHENTICATED`, `FORBIDDEN`, `INVALID_CREDENTIALS`, `USERNAME_EXISTS`, `NICKNAME_EXISTS`, `ALREADY_LOGGED_IN`, `ACCOUNT_LOCKED`, `INVALID_PASSWORD`).
- `201–210`: Lỗi phòng đua (`ROOM_NOT_FOUND`, `ROOM_FULL`, `WRONG_ROOM_PASSWORD`, `ALREADY_IN_ROOM`, `NOT_IN_ROOM`, `NOT_ROOM_HOST`, `INVALID_CAPACITY`, `INVALID_DIFFICULTY`, `INSUFFICIENT_PLAYERS`, `NO_AVAILABLE_TEXT`).
- `301–309`: Lỗi trận đua & tính điểm (`RACE_NOT_FOUND`, `INVALID_RACE_ID`, `ALREADY_FINISHED`, `RACE_TIMEOUT`, `INVALID_PROGRESS`, `INVALID_FINISH_LENGTH`, `INVALID_DURATION`, `PARTICIPANT_DNF`, `RESULT_NOT_READY`).
- `401–404`: Lỗi Chat (`EMPTY_MESSAGE`, `CHAT_TOO_LONG`, `RECIPIENT_OFFLINE`, `CHAT_DISABLED`).
- `501–505`: Lỗi Database & Xếp hạng (`DATABASE_UNAVAILABLE`, `PERSISTENCE_FAILED`, `RESULT_NOT_FOUND`, `INVALID_DATE_RANGE`, `INVALID_PAGINATION`).
- `601–607`: Lỗi Quản trị Admin (`TEXT_NOT_FOUND`, `INVALID_TEXT_CONTENT`, `INVALID_TEXT_LENGTH`, `TEXT_VERSION_CONFLICT`, `FILE_STORAGE_ERROR`, `CHECKSUM_MISMATCH`, `ACCOUNT_NOT_FOUND`).
- `701–705`: Lỗi Luyện tập đơn (`PRACTICE_ALREADY_ACTIVE`, `PRACTICE_NOT_FOUND`, `INVALID_PRACTICE_ID`, `PRACTICE_TIMEOUT`, `PRACTICE_ALREADY_FINISHED`).

### 2.4. Giới hạn nghiệp vụ & đồng bộ (`common/constants.py`)
- Số người trong phòng: `MIN_ROOM_PLAYERS = 2`, `MAX_ROOM_PLAYERS = 8`.
- Timeout chờ sẵn sàng: `30s`; Đếm ngược: `3s`; Thời gian tối đa 1 trận đua: `180s`.
- Heartbeat: gửi `PING` mỗi `10.0s`, quá `30.0s` không nhận phản hồi sẽ đóng kết nối.
- Giới hạn tiến độ: Client gửi tối đa `5` gói `PROGRESS/giây` (`0.2s/gói`); Server phát bản tin `RACE` snapshot cho cả phòng mỗi `0.2s` (`200 ms`).
- Điều kiện hợp lệ lên bảng xếp hạng: `accuracy >= 80%` (`MIN_RANKING_ACCURACY_PERCENT = 80`) và tài khoản thuộc vai trò `PLAYER`.

---

## 3. Kiến trúc Đa luồng & Single-Writer trên Server

### 3.1. Phân tầng trên Server

| Tầng | Thành phần chính | Trách nhiệm |
|---|---|---|
| **Network (`server/network/`)** | `TCPServer`, `ConnectionManager`, `Connection`, `ReceiveWorker`, `SendWorker`, `UDPDiscoveryServer` | Chấp nhận socket TCP, tách frame `\n`, đẩy message vào hàng đợi nhận, gửi phản hồi qua queue bất đồng bộ, và lắng nghe UDP `DISCOVER`. |
| **Application (`server/application/`)** | `NetworkAdapter`, `EventAdmission`, `ApplicationCoordinator`, `CommandDispatcher`, `AuthorizationService`, `SessionRegistry`, `Scheduler`, `EventPublisher`, `BackgroundWorkerPool`, `ApplicationLifecycle` | Tiếp nhận event FIFO có đánh số thứ tự (`sequence`) và timestamp monotonic; điều phối xử lý tuần tự trên `ApplicationCoordinator`; phân quyền theo `ConnectionState`, `ActivityState`, `Role`; quản lý timer (`HEARTBEAT`, `ROOM_WAIT`, `RACE_COUNTDOWN`, `RACE_TIMEOUT`, `RACE_BATCH`, `PRACTICE_*`); shutdown an toàn (`drain` & `seal`). |
| **Runtime (`server/runtime.py`)** | `ServerRuntime` | Điểm lắp ráp toàn bộ ứng dụng Server: nối tất cả handler lệnh, timer, DB job, và persistence callback. |
| **Business (`server/business/`)** | `LobbyService`, `RoomRegistry`, `RoomService`, `RaceEngine`, `ProgressService`, `ScoringEngine`, `TextProvider`, `PracticeEngine`, `passwords.py` | Chứa toàn bộ logic thuần nghiệp vụ (không đụng trực tiếp I/O mạng hay DB). |
| **Persistence (`server/persistence/`)** | `DbWriter`, `jobs.py` | Luồng `db-writer` chuyên trách ghi tuần tự kết quả trận đấu (`RacePersistenceJob`) và luyện tập (`PracticePersistenceJob`) xuống DB, hỗ trợ retry hữu hạn khi lỗi tạm thời và phát sự kiện `SAVE_STATUS`. |
| **Repositories (`server/repositories/`)** | `AccountRepository`, `RaceRepository` | Thực thi SQL qua `psycopg`, quản lý file văn bản trong `data/texts/` theo cơ chế atomic rename + kiểm tra hash `SHA-256`. |

### 3.2. Luồng xử lý một yêu cầu điển hình
1. `ReceiveWorker` đọc bytes từ socket, tách frame theo `\n`, decode VTRP thành `DecodedMessage` và đưa vào `EventAdmission` qua `NetworkAdapter`.
2. `ApplicationCoordinator` lấy từng `ApplicationEvent` ra xử lý nối tiếp (không khóa chồng chéo).
3. `AuthorizationService` kiểm tra trạng thái kết nối (`CONNECTED` / `AUTHENTICATED`), trạng thái hoạt động (`LOBBY` / `IN_ROOM` / `IN_PRACTICE` / `ADMIN_DASHBOARD`) và vai trò (`GUEST` / `PLAYER` / `ADMIN`).
4. `CommandDispatcher` gọi handler tương ứng trong `ServerRuntime`:
   - Nếu là thao tác nhanh trên RAM (tạo phòng, `READY`, `PROGRESS`, `CHAT_ROOM`, `CHAT_PRIVATE`, `CHAT_GLOBAL`, ...): cập nhật trực tiếp business service và phát broadcast (`Audience.ROOM`, `Audience.UNICAST`, `Audience.PARTICIPANTS`) qua `EventPublisher`.
   - Nếu cần truy vấn/ghi PostgreSQL hoặc băm `PBKDF2` (`REGISTER`, `LOGIN`, `UPDATE_PROFILE`, `GET_LEADERBOARD`, `ADD_TEXT`, hoặc `PRACTICE_START` khi bật `with_ghost` cho `PLAYER`): đẩy sang `BackgroundWorkerPool`; khi worker xong, callback đưa sự kiện hoàn tất trở lại `EventAdmission` để `ApplicationCoordinator` cập nhật session và gửi `OK`/`ERR` cho Client.
5. Khi trận đua hoặc bài luyện tập kết thúc: `RaceEngine` / `PracticeEngine` chốt kết quả và gửi `RacePersistenceJob` / `PracticePersistenceJob` sang `DbWriter` để lưu giao dịch nguyên tử (all-or-nothing) vào PostgreSQL, sau đó broadcast `SAVE_STATUS` (`SAVING` -> `SAVED` / `FAILED`).

```mermaid
sequenceDiagram
    autonumber
    participant Client as Client (Send/Receive)
    participant RW as ReceiveWorker
    participant EA as EventAdmission
    participant Coord as ApplicationCoordinator
    participant WP as BackgroundWorkerPool / DbWriter
    participant EP as EventPublisher

    Client->>RW: Frame VTRP (COMMAND | JSON)
    RW->>EA: Đẩy ApplicationEvent vào FIFO
    EA->>Coord: Xử lý tuần tự trên 1 luồng
    Coord->>Coord: AuthorizationService + CommandDispatcher

    alt Thao tác nhanh trên RAM (READY, PROGRESS, CHAT...)
        Coord->>EP: Cập nhật trạng thái & phát OK / Broadcast
        EP->>Client: Gửi phản hồi / Broadcast
    else Cần DB / PBKDF2 / Ghost (LOGIN, LEADERBOARD, PRACTICE_START...)
        Coord->>WP: Submit Job bất đồng bộ (không chặn Coordinator)
        WP-->>EA: Đẩy WORKER_COMPLETED vào FIFO
        EA->>Coord: Xử lý kết quả worker
        Coord->>EP: Phát OK / ERR & dữ liệu kèm theo
        EP->>Client: Gửi phản hồi về Client
    end
```

---

## 4. Kiến trúc Client & Giao diện Desktop (Tkinter)

Client chạy giao diện `Tkinter` trên **Main UI Thread** và tách toàn bộ I/O TCP/UDP sang các luồng nền trong [`client/network/`](client/network/):

### 4.1. Tầng mạng Client (`client/network/`)
- `UDPDiscoveryClient`: Gửi gói UDP broadcast `DISCOVER` trên cổng `8012`, thu thập danh sách Server `HERE` trong LAN (kèm cơ chế retry).
- `NetworkClient`: Quản lý vòng đời socket TCP thô và bộ đệm khung nhận.
- `ClientSendWorker` & `ClientReceiveWorker`: Hai luồng gửi/nhận độc lập tránh treo giao diện Tkinter.
- `RequestTracker`: Khớp phản hồi `OK`/`ERR` theo `req_id` và quản lý timeout từng request (`DEFAULT_REQUEST_TIMEOUT = 5.0s`).
- `ProgressLimiter`: Giới hạn gửi gói `PROGRESS` tối đa 5 lần/giây trong khi người chơi gõ liên tục.
- `ClientSession`: Lớp mặt tiền (facade) tích hợp handshake `HELLO`, gửi lệnh, tương quan response, và đẩy server event vào hàng đợi để UI thread poll an toàn.

### 4.2. Các màn hình & Feature Controllers (`client/features/` & `client/ui/`)
- **Connection (`client/features/connection/`)**: Tìm Server LAN qua UDP hoặc nhập IP/Port thủ công (hỗ trợ Tailscale IP `100.x.x.x`), tích hợp dropdown chọn 4 chủ đề giao diện trên Header.
- **Auth (`client/features/auth/`)**: Đăng nhập tài khoản, Đăng ký tài khoản mới, hoặc Vào nhanh chế độ Khách (`GUEST`).
- **Navigation (`client/ui/sidebar.py`, `client/ui/theme.py`)**: Thanh điều hướng `SidebarNav` bên trái tự động ẩn/hiện mục theo vai trò (`PLAYER` vs `GUEST`); engine `theme.py` dùng `WeakKeyDictionary` hỗ trợ chuyển đổi trực tiếp **4 chủ đề màu** (`Sáng`, `Tối`, `Xanh Đêm`, `Tím Neon`), lưu cấu hình tại `data/ui_theme.json` và dọn tham chiếu qua `release_widget_refs()` khi hủy view.
- **Lobby (`client/features/lobby/`)**: Xem danh sách phòng, lọc/làm mới, tạo phòng mới (`PUBLIC`/`PRIVATE`), vào phòng bằng ID hoặc mật khẩu.
- **Room (`client/features/room/`)**: Danh sách thành viên, đổi độ khó (dành cho chủ phòng), nút Sẵn sàng / Hủy sẵn sàng, khung chat trong phòng.
- **Race (`client/features/race/`)**:
  - `typing_engine.py`: Kết hợp chuẩn hóa **Unicode NFC** với **thuật toán ghép từ DP neo theo ranh giới từ (`common/text_utils.py`)** chống lệch dây chuyền khi gõ sai/thiếu/dư chữ, dư dấu cách liên tiếp, hoặc **quên/bấm dư 1 dấu cách giữa/trong từ**; hỗ trợ hoàn thành khi gõ tới & xong từ cuối cùng, tính Accuracy theo `max(total_chars, len(typed_nfc))`, WPM tạm thời và format danh sách phím hay sai (`parse_char_mistakes`, `format_char_mistakes`).
  - `race_canvas.py`: Vẽ đường đua trực quan cập nhật tiến độ các xe/người chơi theo gói `RACE` từ Server (tự co gọn `compact` khi `>= 4` người, giới hạn chiều cao kèm thanh cuộn khi `5–8` người, hỗ trợ làn xe Ghost nét đứt màu tím và tự đổi màu theo theme hiện hành).
  - `view.py` & `result_view.py`: Đồng hồ đếm ngược, bố cục `grid` cố định chiều cao `typing_input`, thanh cuộn dọc cho `target_text`/`typing_input`, vùng gõ highlight 3 tag (`correct`, `wrong`, `pending`), bảng kết quả chung cuộc hiển thị ký tự hay sai lượt chơi và nút `Chơi lại` (`REPLAY`).
- **Practice (`client/features/practice/`)**: Màn hình luyện tập đơn theo độ khó, đường đua 2 làn thu gọn kèm **Đua với bóng ma (*Ghost Racer*)** từ kỷ lục cá nhân (DB `solo_results` hoặc RAM cache cho Guest/offline-DB), cộng dồn **thống kê phím hay gõ sai theo phiên** và lịch sử luyện tập cá nhân.

```mermaid
flowchart LR
    Input["Gõ phím (Telex/VNI/NFD)"] --> NFC["Chuẩn hóa Unicode NFC"]
    NFC --> Align["Ghép từ DP (_align_word_sequences + _align_word)"]
    Align --> Live["Client - Highlight 3 tag + WPM/Acc tạm tính"]
    Live --> Rate["ProgressLimiter (<= 5/s) -> PROGRESS -> RACE (200ms)"]
    Align --> Finish["Server - ScoringEngine + extract_char_mistakes"]
    Finish --> Out["Kết quả chính thức + Thống kê phím sai + Ghost PB"]
```
- **Chat & Online (`client/features/chat/`)**: Danh sách người chơi trực tuyến, **Kênh chat chung (`CHAT_GLOBAL` / `GLOBAL_MESSAGE`)** ghim sẵn mặc định cùng **Chat riêng 1-1 (`CHAT_PRIVATE`)** và bộ đếm tin chưa đọc (`(X mới)`).
- **Profile & Ranking (`client/features/profile/`, `client/features/ranking/`)**: Hồ sơ & đổi mật khẩu; Bảng xếp hạng tuần (`leaderboard_view.py`), Lịch sử thi đấu (`history_view.py`), Kỷ lục cá nhân (`records_view.py`), Thống kê hiệu suất (`performance_view.py`).
- **Admin Portal (`client/features/admin/`)**: 3 tab quản trị dành riêng cho `ADMIN`:
  1. *Văn bản thi đấu*: thêm mới, tạo phiên bản mới, bật/tắt `ACTIVE`/`INACTIVE`.
  2. *Tài khoản*: phân trang danh sách, khóa/mở khóa (`ACTIVE`/`LOCKED`).
  3. *Thống kê hệ thống*: tổng quan tài khoản, trận đấu, văn bản.

---

## 5. Kiến trúc Cơ sở dữ liệu & Lưu trữ văn bản

Cơ sở dữ liệu sử dụng **PostgreSQL 18** (chạy trong Docker container `ltm15-postgres-1`, port `127.0.0.1:5433`), với schema định nghĩa tại [`database/postgresql/`](database/postgresql/) (kèm bản SQLite đối ứng tại [`database/sqlite/`](database/sqlite/)):

### 5.1. Lược đồ các bảng chính (`01_schema_postgresql.sql` & `02_solo_optional_postgresql.sql`)

| Bảng / View | Khóa chính | Vai trò & Ràng buộc chính |
|---|---|---|
| `accounts` | `account_id` (`BIGINT IDENTITY`) | Lưu `username` (unique, chữ thường), `display_name`, `password_hash` (32 byte PBKDF2-HMAC-SHA256), `password_salt` (>=16 byte), `password_iterations`, `role` (`PLAYER` / `ADMIN`), `status` (`ACTIVE` / `LOCKED`). |
| `typing_texts` | `text_id` (`UUID`) | Thực thể logic của mỗi bài văn bản (`status`: `ACTIVE` / `INACTIVE`, `created_by` FK tới `accounts`). |
| `typing_text_versions` | `text_version_id` (`UUID`) | Phiên bản bất biến (`version_no`) của văn bản: `title`, `difficulty` (`EASY`/`MEDIUM`/`HARD`), `char_count` kiểm tra đúng dải `50–100` / `101–250` / `251–500`, `file_path` (unique), `content_hash` (SHA-256 64 ký tự hex). |
| `races` | `race_id` (`UUID`) | Thông tin 1 trận đua nhiều người (`text_version_id`, `started_at`, `ended_at`, `participant_count` từ 2–8, `end_reason`: `ALL_TERMINAL`/`TIMEOUT`/`SERVER_SHUTDOWN`). |
| `race_results` | `result_id` (`BIGINT IDENTITY`) | Kết quả từng `PLAYER` trong trận (`status`: `COMPLETED` hoặc `DNF`; `rank` `1..8`, `correct_chars`, `duration_ns` từ `1..180_000_000_000`, `dnf_reason`). Unique `(race_id, account_id)` và `(race_id, rank)`. |
| `v_race_scores` *(VIEW)* | — | Tính `wpm` (`12e9 * correct_chars / duration_ns`), `accuracy` (`100.0 * correct_chars / total_chars`) và cờ `eligible` (`role = 'PLAYER'` và `correct_chars * 5 >= char_count * 4`, tức đạt >= 80%). |
| `solo_results` *(P2)* | `practice_id` (`UUID`) | Lưu lịch sử luyện tập đơn (`correct_chars`, `duration_ns`, `started_at`, `finished_at`), tách biệt hoàn toàn khỏi `races`/`race_results`. |

### 5.2. Nguyên lý lưu trữ & xếp hạng chính xác
- **Xếp hạng không dùng số thực làm tròn**: Các truy vấn `03_weekly_leaderboard_postgresql.sql` và `04_personal_record_postgresql.sql` so sánh năng lực WPM bằng **phép nhân chéo số nguyên 64-bit (`BIGINT`)** (`a.correct_chars * b.duration_ns > b.correct_chars * a.duration_ns`), tie-break theo thời điểm hoàn thành sớm hơn rồi `result_id`. *(Lưu ý: `ScoringEngine.calculate()` ở tầng Python tính Accuracy theo `max(total_chars, len(typed_nfc))` để trừ điểm công bằng khi gõ thừa ký tự/dấu cách, còn cột lưu DB vẫn giữ nguyên `correct_chars`, `total_chars`, `duration_ns`.)*
- **Quản lý file văn bản an toàn**: Nội dung thực tế của mỗi phiên bản văn bản được lưu dạng `.txt` (UTF-8 NFC) trong `data/texts/`, ghi qua file tạm rồi atomic rename trước khi commit DB, và luôn đối chiếu `SHA-256` khi đọc nạp vào phòng đua.

---

## 6. Kiến trúc Thư mục Dự án (Đầy đủ)

```text
ltm15-viettype-race/
├── .env.example                                  # Mẫu cấu hình biến môi trường DB
├── .gitignore                                    # Loại trừ .env, .venv, .vscode, __pycache__, data/texts/*.txt, data/ui_theme.json
├── .python-version                               # Chuẩn phiên bản Python 3.12.10
├── bao_cao_nhap.md                               # Bản nháp báo cáo đồ án chuẩn cấu trúc nộp PDF (<= 25 trang)
├── compose.yaml                                  # Cấu hình Docker Compose chạy PostgreSQL 18
├── requirements.txt                              # Danh sách package Python bên thứ 3
├── README.md                                     # Tài liệu giới thiệu, cài đặt, Tailscale, mô phỏng mạng và kiểm thử
├── kiến trúc hệ thống.md                         # Tài liệu kiến trúc chi tiết, cây thư mục & phân công
│
├── common/                                       # Thành phần dùng chung giữa Server và Client
│   ├── __init__.py
│   ├── commands.py                               # Enum ClientCommand (43), ServerMessage (23), DiscoveryMessage (2)
│   ├── constants.py                              # Hằng số giao thức, port, timeout, rate limit, scoring, difficulty
│   ├── enums.py                                  # Enum trạng thái: Role, RoomType, Difficulty, ConnectionState, ActivityState, RaceState...
│   ├── error_codes.py                            # Bảng 58 mã lỗi chuẩn ErrorCode (001..705) và DraftErrorCode
│   ├── models.py                                 # DTO dữ liệu dùng chung (RoomMember, RaceSnapshot, v.v.)
│   ├── protocol.py                               # Encoder/Decoder bản tin VTRP, kiểm tra strict JSON và wire format
│   ├── text_utils.py                             # Chuẩn hóa NFC, ghép từ DP chống thiếu/dư dấu cách, căn chỉnh ký tự & trích xuất ký tự sai
│   └── validators.py                             # Kiểm tra hợp lệ payload theo từng ClientCommand (gồm `BOOLEAN` & `with_ghost`)
│
├── server/                                       # Mã nguồn phía Máy chủ
│   ├── __init__.py
│   ├── __main__.py                               # Entry point `python -m server`
│   ├── config.py                                 # Phân tích tham số CLI (`parse_server_args`, `ServerConfig`)
│   ├── runtime.py                                # `ServerRuntime`: lắp ráp handlers, timer, DB writer và lifecycle
│   ├── application/                              # Tầng điều phối ứng dụng (Single-Writer)
│   │   ├── __init__.py
│   │   ├── authorization.py                      # Kiểm tra quyền theo Role, ConnectionState, ActivityState
│   │   ├── command_dispatcher.py                 # Định tuyến ClientCommand tới handler đã đăng ký
│   │   ├── coordinator.py                        # `ApplicationCoordinator`: 1 luồng xử lý tuần tự toàn bộ sự kiện
│   │   ├── event_admission.py                    # Hàng đợi nhận sự kiện FIFO thread-safe, đánh số sequence
│   │   ├── event_publisher.py                    # Phát sự kiện ra nhiều đối tượng đích, cô lập client chậm
│   │   ├── events.py                             # Định nghĩa sự kiện nội bộ (EventType, TimerPayload, CompletionPayload...)
│   │   ├── lifecycle.py                          # `ApplicationLifecycle`: khởi động và graceful shutdown
│   │   ├── network_adapter.py                    # Cầu nối giữa TCPServer/ConnectionManager và EventAdmission
│   │   ├── scheduler.py                          # Hàng đợi hẹn giờ cho Heartbeat, Countdown, Race Batch, Timeout
│   │   ├── session_registry.py                   # Quản lý phiên kết nối, nickname, trạng thái phòng/luyện tập/admin
│   │   └── worker_pool.py                        # `BackgroundWorkerPool`: xử lý bất đồng bộ auth, query DB, file I/O
│   ├── business/                                 # Tầng nghiệp vụ thuần túy
│   │   ├── __init__.py
│   │   ├── auth/
│   │   │   ├── __init__.py
│   │   │   └── passwords.py                      # Băm và xác minh mật khẩu PBKDF2-HMAC-SHA256
│   │   ├── lobby/
│   │   │   ├── __init__.py
│   │   │   └── lobby_service.py                  # Lấy danh sách phòng theo bộ lọc và phân trang
│   │   ├── room/
│   │   │   ├── __init__.py
│   │   │   ├── room_registry.py                  # Lưu trữ và tra cứu các phòng trong bộ nhớ
│   │   │   └── room_service.py                   # Tạo phòng, vào/rời phòng, mật khẩu phòng, đổi độ khó, READY/UNREADY
│   │   ├── race/
│   │   │   ├── __init__.py
│   │   │   ├── models.py                         # State model cho RaceSession và Participant
│   │   │   ├── practice_engine.py                # Nghiệp vụ luyện tập đơn (Solo Practice)
│   │   │   ├── progress_service.py               # Rate limit 5 PROGRESS/s và tạo RACE snapshot mỗi 200ms
│   │   │   ├── race_engine.py                    # Vòng đời trận đấu: countdown, start, finish, DNF, replay, cancel
│   │   │   ├── scoring_engine.py                 # Tính WPM, độ chính xác (%) và xếp hạng kết quả
│   │   │   └── text_provider.py                  # Chọn & nạp snapshot văn bản thi đấu (có fallback khi không bật DB)
│   │   ├── admin/__init__.py
│   │   ├── chat/__init__.py
│   │   ├── player/__init__.py
│   │   ├── practice/__init__.py
│   │   └── ranking/__init__.py
│   ├── network/                                  # Tầng giao tiếp TCP/UDP mức thấp trên Server
│   │   ├── __init__.py
│   │   ├── connection.py                         # Đại diện 1 kết nối TCP client, bộ đệm khung và enqueue gửi
│   │   ├── connection_manager.py                 # Quản lý tập kết nối đang mở và giới hạn max_clients
│   │   ├── receive_worker.py                     # Luồng đọc TCP stream, tách dòng và báo lỗi giao thức
│   │   ├── send_worker.py                        # Luồng ghi TCP frame từ hàng đợi gửi của từng kết nối
│   │   ├── tcp_server.py                         # Socket TCP lắng nghe và accept kết nối mới
│   │   └── udp_discovery.py                      # `UDPDiscoveryServer`: trả lời DISCOVER bằng HERE (hỗ trợ `--loss`)
│   ├── persistence/                              # Tầng lưu trữ bất đồng bộ
│   │   ├── __init__.py
│   │   ├── db_writer.py                          # Luồng `db-writer` lưu tuần tự RacePersistenceJob & PracticePersistenceJob
│   │   └── jobs.py                               # Định nghĩa job và bản ghi kết quả người chơi
│   ├── repositories/                             # Tầng truy xuất PostgreSQL & hệ thống file
│   │   ├── __init__.py
│   │   ├── account_repository.py                 # CRUD tài khoản, đăng ký/đăng nhập, khóa/mở khóa, thống kê account
│   │   └── race_repository.py                    # Lưu trận đua/luyện tập, leaderboard, records, history, performance, quản lý văn bản + SHA-256
│   └── infrastructure/__init__.py
│
├── client/                                       # Mã nguồn phía Máy khách (Desktop Tkinter)
│   ├── __init__.py
│   ├── __main__.py                               # Entry point `python -m client` (default TCP 9012, UDP 8012)
│   ├── network/                                  # Tầng mạng và đồng bộ phiên trên Client
│   │   ├── __init__.py
│   │   ├── client_session.py                     # Quản lý phiên VTRP: handshake HELLO, gửi lệnh, nhận event
│   │   ├── network_client.py                     # Bao bọc kết nối TCP và vòng đời transport
│   │   ├── progress_limiter.py                   # Giới hạn tần suất gửi PROGRESS <= 5 gói/giây
│   │   ├── receive_worker.py                     # Luồng nền nhận & decode ServerMessage
│   │   ├── request_tracker.py                    # Ánh xạ req_id <-> request đang chờ và timeout
│   │   ├── send_worker.py                        # Luồng nền gửi bản tin từ hàng đợi gửi
│   │   └── udp_discovery.py                      # `UDPDiscoveryClient`: gửi UDP broadcast DISCOVER tìm server LAN
│   ├── ui/                                       # Thành phần giao diện dùng chung
│   │   ├── __init__.py
│   │   ├── components/__init__.py
│   │   ├── sidebar.py                            # `SidebarNav`: thanh điều hướng cho PLAYER và GUEST (hỗ trợ multi-theme)
│   │   └── theme.py                              # Live theme engine 4 chủ đề (light/dark/ocean/sunset), WeakKeyDictionary & persistence
│   ├── state/__init__.py
│   └── features/                                 # Kiến trúc MVC/MVP tách theo từng tính năng UI
│       ├── __init__.py
│       ├── connection/                           # Kết nối Server LAN / IP thủ công
│       │   ├── __init__.py
│       │   ├── controller.py
│       │   └── view.py
│       ├── auth/                                 # Đăng nhập, Đăng ký, Chơi khách (Guest)
│       │   ├── __init__.py
│       │   ├── controller.py
│       │   └── view.py
│       ├── lobby/                                # Sảnh chờ, danh sách phòng, tạo & vào phòng
│       │   ├── __init__.py
│       │   ├── controller.py
│       │   └── view.py
│       ├── room/                                 # Phòng chờ thi đấu (READY, chọn độ khó, thành viên, chat phòng)
│       │   ├── __init__.py
│       │   └── view.py
│       ├── race/                                 # Đường đua thời gian thực & kết quả
│       │   ├── __init__.py
│       │   ├── race_canvas.py                    # Vẽ thanh tiến độ xe đua trên Tkinter Canvas
│       │   ├── result_view.py                    # Bảng xếp hạng chung cuộc sau trận và nút Chơi lại
│       │   ├── typing_engine.py                  # Kiểm tra gõ tiếng Việt NFC, tính đúng/sai & WPM tạm thời
│       │   └── view.py                           # Giao diện đếm ngược, văn bản đua và khung nhập liệu
│       ├── practice/                             # Chế độ luyện tập đơn & lịch sử luyện tập
│       │   ├── __init__.py
│       │   ├── controller.py
│       │   └── view.py
│       ├── chat/                                 # Danh sách người chơi trực tuyến, Chat chung & Chat riêng
│       │   ├── __init__.py
│       │   ├── controller.py
│       │   └── online_view.py
│       ├── profile/                              # Xem/sửa thông tin cá nhân & đổi mật khẩu
│       │   ├── __init__.py
│       │   └── view.py
│       ├── ranking/                              # Thống kê & Xếp hạng
│       │   ├── __init__.py
│       │   ├── controller.py
│       │   ├── history_view.py                   # Lịch sử đấu và chi tiết từng trận
│       │   ├── leaderboard_view.py               # Bảng xếp hạng tuần
│       │   ├── performance_view.py               # Biểu đồ/chỉ số thống kê hiệu suất cá nhân
│       │   └── records_view.py                   # Kỷ lục cá nhân theo độ khó
│       └── admin/                                # Cổng Quản trị dành cho tài khoản ADMIN
│           ├── __init__.py
│           ├── controller.py
│           └── view.py
│
├── database/                                     # Script SQL thiết kế & kiểm thử cơ sở dữ liệu
│   ├── README.md                                 # Ghi chú quy ước schema, giao dịch và kiểm thử SQLite
│   ├── test_sqlite.py                            # Script chạy test cục bộ schema & query SQLite trong RAM
│   ├── postgresql/                               # Bộ SQL chuẩn cho PostgreSQL 18
│   │   ├── 01_schema_postgresql.sql              # 5 bảng chính + view v_race_scores
│   │   ├── 02_solo_optional_postgresql.sql       # Bảng solo_results cho luyện tập đơn
│   │   ├── 03_weekly_leaderboard_postgresql.sql  # Truy vấn xếp hạng tuần chính xác bằng nhân chéo BIGINT
│   │   ├── 04_personal_record_postgresql.sql     # Truy vấn kỷ lục cá nhân
│   │   └── 05_history_postgresql.sql             # Truy vấn lịch sử thi đấu (kể cả DNF)
│   ├── sqlite/                                   # Bộ SQL đối ứng cho SQLite >= 3.37
│   │   ├── 01_schema_sqlite.sql
│   │   ├── 02_solo_optional_sqlite.sql
│   │   ├── 03_weekly_leaderboard_sqlite.sql
│   │   ├── 04_personal_record_sqlite.sql
│   │   └── 05_history_sqlite.sql
│   └── seed/texts/.gitkeep
│
├── experiments/                                  # Thực nghiệm đánh giá hiệu năng mạng
│   ├── __init__.py
│   ├── run_all.py                                # Script chạy cả 3 thực nghiệm và xuất báo cáo JSON/CSV
│   ├── tcp_rtt_benchmark.py                      # Đo RTT (min/mean/p95/max) & throughput TCP với 1, 2, 4 clients
│   ├── udp_loss_experiment.py                    # Đo tỷ lệ thành công & độ trễ UDP Discovery ở mức loss 0%, 25%, 50%
│   ├── progress_sync_benchmark.py                # Đo tần suất gói & độ trễ lan truyền snapshot PROGRESS -> RACE
│   └── results/
│       ├── latest_summary.json                   # Kết quả tổng hợp gần nhất (JSON)
│       └── tcp_rtt_summary.csv                   # Bảng số liệu TCP RTT (CSV)
│
├── tests/                                        # Kiểm thử tự động (unittest)
│   ├── __init__.py
│   ├── fixtures/.gitkeep
│   ├── helpers/__init__.py
│   ├── unit/                                     # 45 file unit test (501 ca) cho common, network, application, business, client, UI/theme, experiments
│   └── integration/                              # 12 file integration test (93 ca) nối socket TCP/UDP thật & full luồng nghiệp vụ
│
├── data/                                         # Dữ liệu runtime cục bộ (data/texts/*.txt, data/ui_theme.json — không commit)
├── docker/                                       # Thư mục cấu hình container (postgres, pgadmin)
├── docs/                                         # Tài liệu thiết kế & đặc tả dự án theo giai đoạn
│   ├── 00_DOC_TRUOC.txt                          # Hướng dẫn tổng quan bộ tài liệu thiết kế
│   ├── DANH_MUC_FILE.txt                         # Danh mục tài liệu thiết kế ban đầu
│   ├── 00-original-brief/                        # Đề bài gốc môn Lập trình mạng (PDF)
│   ├── 01-requirements/                          # Đặc tả yêu cầu SRS v1.0 (DOCX, PDF)
│   ├── 02-use-cases/                             # Actors, Use Cases v1.0, Traceability Matrix & sơ đồ UML
│   ├── 03-protocol/                              # Đặc tả giao thức VTRP Protocol Specification v1.0
│   ├── 04-architecture/                          # Kiến trúc hệ thống v1.0 & sơ đồ Class/Component/Deployment
│   ├── 05-database/                              # Thiết kế Database v1.0, ERD (.dbml/.png/.svg) & SQL tham chiếu
│   ├── 06-workflows/                             # Thiết kế Workflow v1.0 & 25 sơ đồ WF-01..WF-25
│   ├── 07-ui-ux/                                 # Đặc tả UI/UX v1.0, 21 mockup màn hình & HTML Prototype
│   ├── 08-project-structure/                     # Thiết kế cấu trúc thư mục v1.0 & file catalog
│   ├── 09-task-assignment/                       # Project Tracker & bảng theo dõi phân công ban đầu (.xlsx)
│   └── 10-development/.gitkeep                   # Tài liệu giai đoạn triển khai bổ sung
├── assets/                                       # Tài nguyên đồ họa (branding, icons, vehicles)
└── tools/                                        # Công cụ hỗ trợ cục bộ
```

---

## 7. Phân công Công việc Chi tiết (Theo Lịch sử Tích hợp Thực tế)

Dự án gồm **5 thành viên**, mỗi thành viên làm việc trên nhánh `feature_branch_*` riêng biệt, viết code kèm unit test & integration test và tích hợp tuần tự qua Pull Request vào `develop`:

### 7.1. Nguyên — `feature_branch_Nguyen` (PR `#1`, `#2`)
- **Trọng tâm**: Hạ tầng hệ thống, Giao thức VTRP v1.0, Tầng mạng TCP/UDP, Lõi Single-Writer Server, Xác thực & Kết nối Client.
- **Các module/file đã triển khai**:
  - **Cấu hình & Hạ tầng**: `compose.yaml`, `requirements.txt`, `.gitignore`, `.env.example`, `.python-version`, cấu trúc dự án v1.2.
  - **Giao thức dùng chung (`common/`)**: `commands.py`, `constants.py`, `enums.py`, `error_codes.py`, `models.py`, `protocol.py`, `validators.py`.
  - **Mạng Server & Client**: toàn bộ `server/network/*`, `client/network/*` (`ClientSession`, `NetworkClient`, `RequestTracker`, `SendWorker`, `ReceiveWorker`, `UDPDiscoveryClient`), `server/config.py`, `server/__main__.py`, `client/__main__.py`.
  - **Application Core (`server/application/`)**: `events.py`, `event_admission.py`, `coordinator.py`, `authorization.py`, `command_dispatcher.py`, `event_publisher.py`, `worker_pool.py`, `lifecycle.py`, `network_adapter.py`, `session_registry.py`.
  - **Xác thực & Giao diện khởi đầu**: `server/business/auth/passwords.py`, phiên `GUEST`, `REGISTER`/`LOGIN`/`LOGOUT`/`QUIT`, heartbeat `PING`/`PONG`, bước đầu `AccountRepository`, `client/features/connection/*`, `client/features/auth/*`, `client/ui/theme.py`.
  - **Kiểm thử**: Bộ unit test nền tảng `common/`, `server/network/`, `server/application/`, `client/network/` và các integration test kết nối/handshake/runtime.

### 7.2. Hằng — `feature_branch_Hang` (PR `#3`)
- **Trọng tâm**: Cơ sở dữ liệu PostgreSQL/SQLite, Sảnh chờ, Phòng đua, Động cơ Đua thời gian thực, Lưu trữ bất đồng bộ & Giao diện Đua/Xếp hạng.
- **Các module/file đã triển khai**:
  - **Database (`database/`)**: `01_schema_*.sql` đến `05_history_*.sql` cho cả PostgreSQL và SQLite, `database/README.md`, `database/test_sqlite.py`.
  - **Business & Server**: `common/text_utils.py`, `server/application/scheduler.py`, `server/business/lobby/lobby_service.py`, `server/business/room/room_registry.py`, `room_service.py`, `server/business/race/*` (`models.py`, `race_engine.py`, `progress_service.py`, `scoring_engine.py`, `text_provider.py`).
  - **Persistence & Repositories**: `server/persistence/db_writer.py`, `jobs.py`, triển khai đầy đủ `AccountRepository` và `RaceRepository`.
  - **Giao diện Client**: `client/ui/sidebar.py` (`SidebarNav`), `client/features/lobby/*`, `client/features/room/view.py`, `client/features/race/*` (`typing_engine.py`, `race_canvas.py`, `view.py`, `result_view.py`), `client/network/progress_limiter.py`, `client/features/ranking/` (`controller.py`, `leaderboard_view.py`, `history_view.py`, `records_view.py`).
  - **Kiểm thử**: `test_lobby_service.py`, `test_room_service.py`, `test_race_engine.py`, `test_scoring_and_progress.py`, `test_scheduler.py`, `test_db_writer.py`, `test_race_view.py`, `test_room_view.py`, `test_ranking_and_sidebar.py`, `tests/integration/test_race_lifecycle.py`, `test_ranking_flow.py`.

### 7.3. Huyền — `feature_branch_Huyen` (PR `#4`)
- **Trọng tâm**: Hồ sơ cá nhân, Đổi mật khẩu và Chế độ Luyện tập đơn (Solo Practice).
- **Các module/file đã triển khai**:
  - **Server & Database**: `server/business/race/practice_engine.py`, tích hợp các lệnh `GET_PROFILE`, `UPDATE_PROFILE`, `CHANGE_PASSWORD`, `PRACTICE_START`, `PRACTICE_FINISH`, `PRACTICE_CANCEL`, `GET_PRACTICE_HISTORY` trong `server/runtime.py`, `session_registry.py`, `db_writer.py`, `jobs.py`, `account_repository.py`, `race_repository.py`.
  - **Giao diện Client**: `client/features/profile/view.py` (cập nhật tên hiển thị & đổi mật khẩu), `client/features/practice/controller.py` và `client/features/practice/view.py` (giao diện luyện tập đơn + xem lịch sử luyện tập).
  - **Kiểm thử**: `tests/unit/test_practice_engine.py`, `tests/integration/test_practice_flow.py` và cập nhật test tích hợp hồ sơ/xếp hạng.

### 7.4. My — `feature_branch_My` (PR `#5`)
- **Trọng tâm**: Trực tuyến & Chat thời gian thực (Phòng / Riêng tư) và Bộ Thực nghiệm Mạng.
- **Các module/file đã triển khai**:
  - **Trực tuyến & Chat**: Tích hợp `LIST_ONLINE`, `ONLINE_UPDATE`, `CHAT_ROOM`, `CHAT_PRIVATE`, `CHAT_MESSAGE`, `PRIVATE_MESSAGE` trong `server/runtime.py`, `session_registry.py`, `client_session.py`, `client/features/chat/` (`controller.py`, `online_view.py`), khung chat phòng trong `client/features/room/view.py`, mục điều hướng trong `client/ui/sidebar.py`.
  - **Thực nghiệm mạng (`experiments/`)**: `tcp_rtt_benchmark.py`, `udp_loss_experiment.py`, `progress_sync_benchmark.py`, `run_all.py`, xuất số liệu `latest_summary.json` và `tcp_rtt_summary.csv`.
  - **Kiểm thử**: `tests/unit/test_chat_and_online.py`, `tests/unit/test_experiments.py`, `tests/integration/test_chat_online_flow.py`.

### 7.5. Trang — `feature_branch_Trang` (PR `#6`)
- **Trọng tâm**: Cổng Quản trị Admin (Quản lý văn bản, tài khoản, thống kê hệ thống) và Thống kê Hiệu suất người chơi.
- **Các module/file đã triển khai**:
  - **Admin & Performance trên Server**: Tích hợp `LIST_TEXTS`, `GET_TEXT`, `ADD_TEXT`, `UPDATE_TEXT`, `SET_TEXT_STATUS`, `GET_STATS`, `LIST_ACCOUNTS`, `SET_ACCOUNT_STATUS`, `GET_PERFORMANCE` trong `server/runtime.py`, `session_registry.py`, `race_engine.py`, `practice_engine.py`, `account_repository.py`, `race_repository.py` (lưu file văn bản atomic, đối chiếu `SHA-256`, quản lý version, chặn tài khoản `LOCKED`).
  - **Giao diện Client**: `client/features/admin/` (`controller.py`, `view.py` với 3 tab Văn bản thi đấu / Tài khoản / Thống kê hệ thống), `client/features/ranking/performance_view.py` (tab *Hiệu suất* trên Sidebar), phân nhánh giao diện đăng nhập Admin trong `client/features/connection/view.py` và `client/features/auth/view.py`.
  - **Kiểm thử**: `tests/unit/test_admin_and_performance.py`, `tests/integration/test_admin_and_performance_flow.py`.

### 7.6. Các nâng cấp chung sau tích hợp (Đã hợp nhất hoàn chỉnh vào `main` tại PR `#8` — `57713e7`)
- **Giao diện đa chủ đề (4 theme màu live)** (`main`, commit `d1dc947`): Thiết kế live theme engine trong `client/ui/theme.py` + kết nối toàn bộ 16 file giao diện, lưu cấu hình `data/ui_theme.json`, bổ sung `tests/unit/test_ui_theme.py`.
- **So khớp gõ phím neo theo ranh giới từ & công thức Accuracy công bằng** (`feat/word-aligned-typing`, commit `1ea484a`): Nâng cấp `common/text_utils.py`, `typing_engine.py`, `scoring_engine.py`, `race/view.py`, `practice/view.py`, `tests/unit/test_scoring_and_progress.py`, `test_race_view.py`, `test_practice_engine.py` và `tests/integration/test_race_lifecycle.py`.
- **Kênh chat chung (`CHAT_GLOBAL` / `GLOBAL_MESSAGE`) & Tài liệu đồ án** (`feat/global-chat`, commit `8ab58d3`, `8bacc9d`, `741673f`): Bổ sung lệnh giao thức VTRP, broadcast `Audience.PARTICIPANTS`, UI `OnlineChatView` ghim sẵn kênh chung + badge tin chưa đọc, cập nhật `README.md` (Tailscale, `--loss` & mô phỏng mạng) và soạn `bao_cao_nhap.md`.
- **Thống kê phím hay sai, Ghost Racer, Ghép từ DP & Tối ưu UI 4–8 người** (`feat/weak-keys-and-ghost`, commits `433a65d`, `c08ca2a` → PR `#8` `57713e7` trên `main`):
  - *Thống kê ký tự sai (`extract_char_mistakes`)*: Chạy tại `common/text_utils.py` sau khi nộp bài (`ScoringEngine.calculate`), trả `"mistakes"` trong `PRACTICE_FINISH`/`FINISH`, hiển thị trong `PracticeView` (cộng dồn phiên) và `RaceView`/`ResultView` mà không làm thay đổi số lượng lệnh VTRP (`43/23`, `58` mã lỗi) hay schema DB.
  - *Ghost Racer*: Thêm tùy chọn `with_ghost` trong `common/validators.py` (`PRACTICE_START`), truy vấn bất đồng bộ kỷ lục từ bảng `solo_results` hiện có (`JOIN typing_text_versions JOIN typing_texts WHERE tt.status = 'ACTIVE'`) qua `BackgroundWorkerPool` (`RaceRepository.get_best_solo_ghosts`) kèm cache RAM cho Guest/offline-DB trong `server/runtime.py`, chọn ưu tiên bài đã có kỷ lục (`TextProvider.select_for_practice`), và hiển thị đường đua 2 làn trên `RaceCanvas` trong `PracticeView`.
  - *Ghép từ DP & Bố cục `4–8` người*: Mở rộng `_align_word_sequences` xử lý thiếu/dư 1 khoảng trắng (`merge_target`/`split_typed`), tự động thu gọn `RaceCanvas` từ `>= 4` người + thanh cuộn dọc khi `> 4` người (`_MAX_VISIBLE_HEIGHT = 148`), cố định chiều cao `typing_input` bằng `grid minsize` + scrollbar dọc trên `RaceView` và `PracticeView`.

---

## 8. Tóm tắt Bộ Thực nghiệm Mạng (`experiments/`)

Hệ thống tích hợp sẵn 3 bài đo kiểm tự động chạy qua `python -m experiments.run_all`:
1. **`tcp_rtt_benchmark.py`**: Đo độ trễ khứ hồi (RTT `min`, `mean`, `p95`, `max`) và thông lượng (`req/s`) với số Client đồng thời tăng dần (`1`, `2`, `4` clients; `15` requests/client).
2. **`udp_loss_experiment.py`**: Mô phỏng Server rơi gói UDP (`loss = 0%, 25%, 50%`) và kiểm chứng cơ chế retry phía `UDPDiscoveryClient` giúp duy trì tỷ lệ tìm thấy Server ở mức cao cùng thời gian khám phá trung bình tương ứng.
3. **`progress_sync_benchmark.py`**: Đo lường hiệu quả gộp snapshot `RACE` mỗi `200ms` so với gửi `100ms`, kiểm chứng giới hạn băng thông và độ trễ lan truyền cập nhật tiến độ đến các Client trong phòng.

---

## 9. Trạng thái Đồng bộ cho Nhóm & Viết Báo cáo (`main`)

- **Nhánh làm việc chuẩn:** Toàn bộ mã nguồn mới nhất đã được hợp nhất về nhánh **`main`** (`57713e7`, PR `#8`). Mọi thành viên trong nhóm chỉ cần đồng bộ `git checkout main && git pull origin main` trước khi chạy demo hoặc chụp ảnh minh họa.
- **Số liệu kiểm chứng mới nhất trên `main`:**
  - `.\.venv\Scripts\python.exe -m unittest discover -s tests/unit` → **501/501 tests passed (`OK`)** (`45` tệp).
  - `.\.venv\Scripts\python.exe -m unittest discover -s tests/integration` → **93 tests run (`81` ca không phụ thuộc PostgreSQL passed; `12` ca PostgreSQL trong `test_server_runtime.py` tự skip nếu chưa đặt `LTM15_TEST_POSTGRES_DSN`)**.
- **Tài liệu dùng chung để viết báo cáo (`<= 25 trang` PDF):**
  - Bản nháp chữ sẵn cấu trúc: [`bao_cao_nhap.md`](bao_cao_nhap.md) (có ghi rõ vị trí cần chèn ảnh sơ đồ từ `docs/` và bảng phân công ở Phụ lục A/B).
  - Kho sơ đồ độ phân giải cao (PNG/SVG): `docs/02-use-cases/UML_Traceability/`, `docs/04-architecture/Diagrams/`, `docs/05-database/ERD/`, `docs/06-workflows/Diagrams/`.
