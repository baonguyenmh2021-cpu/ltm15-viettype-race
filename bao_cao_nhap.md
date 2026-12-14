# BÁO CÁO ĐỒ ÁN MÔN HỌC LẬP TRÌNH MẠNG (HK1 2026–2027)

> **Thông tin tài liệu báo cáo (`docs/11-report/Nhom15_BaoCao_LTM15.pdf`):**
> - **Phạm vi & độ dài:** Theo quy định Mục 7.1 đề bài gốc ([`docs/00-original-brief/DanhMucDeTai_DoAn_LTMang_HK1_2026-2027.pdf`](docs/00-original-brief/DanhMucDeTai_DoAn_LTMang_HK1_2026-2027.pdf), trang 45), phần nội dung chính của báo cáo được trình bày cô đọng trong giới hạn **≤ 25 trang (không kể Phụ lục)**.
> - **Minh họa & số liệu thực tế:** Toàn bộ sơ đồ trạng thái/kịch bản Mermaid, sơ đồ kiến trúc/ERD từ `docs/`, 6 ảnh chụp giao diện Client Tkinter kết nối Server thật, kết quả kiểm thử tự động & black-box, và bảng số liệu thực nghiệm trong tài liệu này đều được trích xuất trực tiếp từ mã nguồn chạy thực tế.

---

# ĐỀ TÀI LTM15: VIETTYPE RACE — ỨNG DỤNG ĐUA GÕ PHÍM TIẾNG VIỆT NHIỀU NGƯỜI CHƠI QUA MẠNG LAN / TAILSCALE

**Thông tin nhóm thực hiện:**
- **Học phần:** Lập trình mạng (Network Programming) — Học kỳ 1, năm học 2026–2027
- **Đơn vị:** Khoa Toán – Tin, Trường Đại học Sư phạm – Đại học Đà Nẵng
- **Mã đề tài:** `LTM15` *(Đua gõ phím tiếng Việt nhiều người chơi)*
- **Thành viên nhóm (5 thành viên):** Nguyên, Hằng, Huyền, My, Trang

---

## 1. Giới thiệu đề tài, mã đề tài và phạm vi

### 1.1. Bối cảnh và mục tiêu
Gõ phím tiếng Việt nhanh và chính xác đòi hỏi xử lý đúng bảng mã Unicode tiếng Việt (dựng sẵn **NFC** và tổ hợp **NFD** do các bộ gõ Telex/VNI sinh ra) kết hợp khả năng đồng bộ tiến độ thời gian thực giữa nhiều máy tính trong cùng mạng cục bộ (**LAN**) hoặc mạng riêng ảo mesh (**Tailscale VPN**). Xuất phát từ khung phòng chat nền TCP và UDP Discovery đã xây dựng qua các bài tập nhóm, đề tài **LTM15 — VietType Race** mở rộng thành hệ thống Client–Server hoàn chỉnh cho phép `2–8` người chơi thi đấu gõ phím trực tiếp trên đường đua trực quan, đồng thời hỗ trợ luyện tập cá nhân, trò chuyện chung/riêng và quản trị hệ thống.

### 1.2. Phạm vi chức năng và các vai trò người dùng
Hệ thống phục vụ **3 vai trò độc lập** được kiểm soát chặt chẽ tại Server:
1. **GUEST (Khách):** Tham gia nhanh bằng nickname (không trùng tên đang online hoặc username đã đăng ký), vào sảnh chờ, tạo/tham gia phòng Public hoặc Private, đua nhiều người, luyện tập đơn (không lưu CSDL), chat chung / chat riêng / chat phòng và xem bảng xếp hạng tuần.
2. **PLAYER (Thành viên có tài khoản):** Có đầy đủ chức năng của Guest kèm đăng ký/đăng nhập bảo mật, tự động lưu lịch sử trận đấu (`race_results`) và luyện tập (`solo_results`), xem kỷ lục cá nhân, lịch sử chi tiết từng trận, biểu đồ hiệu suất theo ngày, cập nhật hồ sơ và đổi mật khẩu.
3. **ADMIN (Quản trị viên):** Truy cập Cổng Quản trị riêng biệt gồm 3 phân hệ: quản lý kho văn bản thi đấu (thêm mới, tạo phiên bản bất biến kèm kiểm tra toàn vẹn `SHA-256`, bật/tắt `ACTIVE`/`INACTIVE`), quản lý tài khoản (`ACTIVE`/`LOCKED`), và xem thống kê dữ liệu & mạng thời gian thực.

---

## 2. Đặc tả giao thức VTRP v1.0 (VietType Race Protocol)

*(Tham chiếu gốc: [`docs/03-protocol/LTM15_VTRP_Protocol_Specification_v1.0.docx`](docs/03-protocol/LTM15_VTRP_Protocol_Specification_v1.0.docx), đã cập nhật bổ sung `CHAT_GLOBAL` / `GLOBAL_MESSAGE`, tùy chọn `with_ghost` ở `PRACTICE_START`, và trường `"mistakes"` ở phản hồi `FINISH` / `PRACTICE_FINISH` theo mã nguồn hiện tại trong `common/commands.py`, `common/validators.py` và `common/error_codes.py` — giữ nguyên 43 lệnh Client, 23 ServerMessage, 58 ErrorCode.)*

### 2.1. Lựa chọn tầng giao vận, cổng sử dụng và cách đóng khung
- **TCP (cổng mặc định `9012`):** Chịu trách nhiệm cho toàn bộ luồng xác thực, quản lý phòng, đồng bộ tiến độ/nộp bài, chat và quản trị. Chọn TCP vì các thông điệp điều khiển, trạng thái sẵn sàng, nội dung đoạn văn tiếng Việt và kết quả về đích yêu cầu **tin cậy, đúng thứ tự và không mất dữ liệu**.
  - **Đóng khung (Framing):** Truyền theo dòng văn bản `UTF-8`, phân cách bằng `\n` (`FRAME_DELIMITER = b"\n"`), kích thước tối đa mỗi frame là `16,384 bytes` (`MAX_TCP_FRAME_BYTES`). Bộ đệm đọc (`FrameBuffer` trong `ReceiveWorker`) cắt dòng an toàn ngay cả khi một lần `recv()` nhận nửa thông điệp hoặc gộp nhiều thông điệp.
  - **Cú pháp bản tin Client → Server và Event đẩy Server → Client:**
    ```text
    <COMMAND>|<JSON_PAYLOAD>\n
    ```
  - **Cú pháp thông báo lỗi Server → Client (`ERR`):**
    ```text
    ERR|<ERROR_CODE>|<JSON_PAYLOAD>\n
    ```
  - **Ràng buộc JSON:** Kiểm soát độ sâu tối đa `32` (`MAX_JSON_DEPTH`), từ chối `NaN`/`Infinity`; mọi request (ngoại trừ 2 lệnh one-way `PROGRESS` và `PONG`) đều phải có trường `req_id` để ghép cặp bất đồng bộ tại `RequestTracker`.
- **UDP Broadcast (cổng mặc định `8012`):** Dùng cho cơ chế tự động tìm Server trong mạng LAN (`DISCOVER` → `HERE`, datagram tối đa `1,024 bytes`). Client đặt timeout `2.0s` và tối đa `3` lần gửi lại (`4` lần thử); khi chạy khác mạng con qua **Tailscale**, Client dự phòng bằng nhập trực tiếp IP Tailscale `100.x.x.x`.

### 2.2. Bảng danh mục thông điệp (43 lệnh Client, 23 thông điệp Server, 2 bản tin UDP)

| Nhóm chức năng | Client → Server (`ClientCommand` — 43 lệnh) | Server → Client (`ServerMessage` — 23 thông điệp) |
|---|---|---|
| **Phản hồi chuẩn** | *(Mọi lệnh có `req_id` trừ `PROGRESS`, `PONG`)* | `OK`, `ERR` |
| **Kết nối & Heartbeat** | `HELLO`, `REGISTER`, `LOGIN`, `GUEST`, `LOGOUT`, `QUIT`, `PONG` *(1-way)* | `PING`, `SESSION_ENDED`, `SERVER_SHUTDOWN` |
| **Hồ sơ & Sảnh chờ** | `GET_PROFILE`, `UPDATE_PROFILE`, `CHANGE_PASSWORD`, `LIST_ONLINE`, `LIST_ROOMS` | `ONLINE_UPDATE`, `ROOM_LIST_CHANGED` |
| **Quản lý phòng** | `CREATE`, `JOIN`, `LEAVE`, `GET_ROOM`, `SET_DIFFICULTY`, `READY`, `UNREADY`, `REPLAY` | `ROOM_UPDATE`, `MEMBER_EVENT` |
| **Đua nhiều người** | `PROGRESS` *(1-way)*, `FINISH`, `GET_RESULT` | `TEXT`, `COUNTDOWN`, `GO`, `RACE`, `RESULT`, `RACE_CANCELLED`, `SAVE_STATUS` |
| **Giao tiếp (Chat)** | `CHAT_ROOM`, `CHAT_PRIVATE`, `CHAT_GLOBAL` *(mới bổ sung)* | `CHAT_MESSAGE`, `PRIVATE_MESSAGE`, `GLOBAL_MESSAGE` *(mới bổ sung)* |
| **Lịch sử & Xếp hạng** | `GET_HISTORY`, `GET_RACE_DETAIL`, `GET_RECORDS`, `GET_LEADERBOARD`, `GET_PERFORMANCE` | *(Trả trong payload `OK`)* |
| **Quản trị Admin** | `LIST_TEXTS`, `GET_TEXT`, `ADD_TEXT`, `UPDATE_TEXT`, `SET_TEXT_STATUS`, `GET_STATS`, `LIST_ACCOUNTS`, `SET_ACCOUNT_STATUS` | *(Trả trong payload `OK`)* |
| **Luyện tập đơn** | `PRACTICE_START`, `PRACTICE_FINISH`, `PRACTICE_CANCEL`, `GET_PRACTICE_HISTORY` | `PRACTICE_TEXT`, `PRACTICE_COUNTDOWN`, `PRACTICE_GO`, `PRACTICE_TIMEOUT` |
| **UDP Discovery** | `DISCOVER` (`udp_port = 8012`) | `HERE` (`server_name`, `tcp_port`, `version`, `nonce`) |

### 2.3. Bảng phân nhóm 58 mã lỗi chuẩn (`common/error_codes.py`)

| Dải mã | Nhóm lỗi | Các mã lỗi tiêu biểu & Ý nghĩa xử lý |
|---|---|---|
| `001–010` | **Protocol & Network** | `001 INVALID_MESSAGE`, `002 UNKNOWN_COMMAND`, `003 INVALID_STATE`, `004 INVALID_ARGUMENT`, `005 MESSAGE_TOO_LARGE`, `006 INVALID_UTF8`, `007 VERSION_MISMATCH`, `008 SERVER_FULL`, `009 INTERNAL_ERROR`, `010 FEATURE_DISABLED`. |
| `101–108` | **Auth & Session** | `101 UNAUTHENTICATED`, `102 FORBIDDEN`, `103 INVALID_CREDENTIALS`, `104 USERNAME_EXISTS`, `105 NICKNAME_EXISTS`, `106 ALREADY_LOGGED_IN`, `107 ACCOUNT_LOCKED`, `108 INVALID_PASSWORD`. |
| `201–210` | **Room Management** | `201 ROOM_NOT_FOUND`, `202 ROOM_FULL`, `203 WRONG_ROOM_PASSWORD`, `204 ALREADY_IN_ROOM`, `205 NOT_IN_ROOM`, `206 NOT_ROOM_HOST`, `207 INVALID_CAPACITY`, `208 INVALID_DIFFICULTY`, `209 INSUFFICIENT_PLAYERS`, `210 NO_AVAILABLE_TEXT`. |
| `301–309` | **Race & Scoring** | `301 RACE_NOT_FOUND`, `302 INVALID_RACE_ID`, `303 ALREADY_FINISHED`, `304 RACE_TIMEOUT`, `305 INVALID_PROGRESS`, `306 INVALID_FINISH_LENGTH`, `307 INVALID_DURATION`, `308 PARTICIPANT_DNF`, `309 RESULT_NOT_READY`. |
| `401–404` | **Chat** | `401 EMPTY_MESSAGE`, `402 CHAT_TOO_LONG`, `403 RECIPIENT_OFFLINE`, `404 CHAT_DISABLED`. |
| `501–505` | **DB & Ranking** | `501 DATABASE_UNAVAILABLE`, `502 PERSISTENCE_FAILED`, `503 RESULT_NOT_FOUND`, `504 INVALID_DATE_RANGE`, `505 INVALID_PAGINATION`. |
| `601–607` | **Administration** | `601 TEXT_NOT_FOUND`, `602 INVALID_TEXT_CONTENT`, `603 INVALID_TEXT_LENGTH`, `604 TEXT_VERSION_CONFLICT`, `605 FILE_STORAGE_ERROR`, `606 CHECKSUM_MISMATCH`, `607 ACCOUNT_NOT_FOUND`. |
| `701–705` | **Solo Practice** | `701 PRACTICE_ALREADY_ACTIVE`, `702 PRACTICE_NOT_FOUND`, `703 INVALID_PRACTICE_ID`, `704 PRACTICE_TIMEOUT`, `705 PRACTICE_ALREADY_FINISHED`. |

### 2.4. Sơ đồ trạng thái phiên & phòng đua

```mermaid
stateDiagram-v2
    [*] --> NEGOTIATING: Mở kết nối TCP
    NEGOTIATING --> CONNECTED: HELLO (version 1.0)
    CONNECTED --> LOBBY: LOGIN / REGISTER / GUEST
    LOBBY --> IN_ROOM: CREATE / JOIN
    IN_ROOM --> LOBBY: LEAVE / Kết thúc phòng
    LOBBY --> IN_PRACTICE: PRACTICE_START
    IN_PRACTICE --> LOBBY: PRACTICE_FINISH / CANCEL / TIMEOUT
    LOBBY --> ADMIN_DASHBOARD: Tài khoản ADMIN
    LOBBY --> [*]: QUIT / Mất kết nối / Timeout 30s
    IN_ROOM --> [*]: QUIT / Mất kết nối
    IN_PRACTICE --> [*]: QUIT / Mất kết nối
```

```mermaid
stateDiagram-v2
    [*] --> WAITING: Tạo phòng (CREATE)
    WAITING --> COUNTDOWN: Mọi người READY hoặc hết 30s chờ (>= 2 người)
    COUNTDOWN --> RACING: Đếm ngược 3..2..1 xong
    COUNTDOWN --> WAITING: Thiếu người (< 2) -> RACE_CANCELLED
    RACING --> FINISHED: Tất cả COMPLETED/DNF hoặc quá giờ 180s
    FINISHED --> WAITING: Chủ phòng bấm REPLAY
```

### 2.5. Ba kịch bản trao đổi điển hình (Sequence Scenarios)
*(Khi xuất Word, có thể chèn kèm các sơ đồ `WF-01..WF-25` trong `docs/06-workflows/Diagrams/`.)*

#### Kịch bản 1: Luồng chuẩn (Happy Path) — Tìm Server, Đăng nhập, Đua nhiều người và Lưu kết quả
```mermaid
sequenceDiagram
    autonumber
    participant A as Client A (Host)
    participant B as Client B
    participant S as Server (Single-Writer)
    participant DB as PostgreSQL (DbWriter)

    A->>S: UDP DISCOVER (Port 8012)
    B->>S: UDP DISCOVER (Port 8012)
    S-->>A: UDP HERE (server_name, tcp_port)
    S-->>B: UDP HERE (server_name, tcp_port)

    A->>S: TCP HELLO + LOGIN / GUEST
    S-->>A: OK + ONLINE_UPDATE
    B->>S: TCP HELLO + LOGIN / GUEST
    S-->>B: OK + ONLINE_UPDATE

    A->>S: CREATE (room_name, capacity, difficulty)
    S-->>A: OK (ROOM_UPDATE)
    B->>S: JOIN (room_id)
    S-->>A: ROOM_UPDATE (2 người)
    S-->>B: ROOM_UPDATE (2 người)

    A->>S: READY
    B->>S: READY
    S-->>A: TEXT + COUNTDOWN (3..2..1) + GO
    S-->>B: TEXT + COUNTDOWN (3..2..1) + GO

    loop Trong khi RACING (giới hạn <= 5 gói/giây)
        A->>S: PROGRESS (correct_chars)
        B->>S: PROGRESS (correct_chars)
        S-->>A: RACE snapshot (gom mỗi 200ms)
        S-->>B: RACE snapshot (gom mỗi 200ms)
    end

    A->>S: FINISH (content)
    S-->>A: OK (rank 1, wpm, accuracy, mistakes)
    B->>S: FINISH (content)
    S-->>B: OK (rank 2, wpm, accuracy, mistakes)
    S-->>A: RESULT (Bảng xếp hạng)
    S-->>B: RESULT (Bảng xếp hạng)
    S->>DB: RacePersistenceJob (Lưu giao dịch)
    DB-->>S: Thành công
    S-->>A: SAVE_STATUS (SAVED)
```

#### Kịch bản 2: Kịch bản lỗi — Gửi sai trạng thái, dữ liệu hỏng hoặc nộp thiếu điều kiện
```mermaid
sequenceDiagram
    participant C as Client (Sai trình tự / Dữ liệu hỏng)
    participant S as Server (ReceiveWorker + Coordinator)

    rect rgba(239, 68, 68, 0.10)
        Note over C,S: 1. Gửi lệnh sai trạng thái
        C->>S: FINISH khi đang COUNTDOWN (chưa có GO)
        S-->>C: ERR | 003 (INVALID_STATE)
    end

    rect rgba(245, 158, 11, 0.12)
        Note over C,S: 2. Nộp bài thiếu từ / dư từ / quá ngắn
        C->>S: FINISH ("chỉ vài từ")
        S-->>C: ERR | 306 (INVALID_FINISH_LENGTH)
        Note right of C: Client gọi handle_finish_rejected() mở lại ô gõ
    end

    rect rgba(59, 130, 246, 0.10)
        Note over C,S: 3. Dữ liệu vi phạm giao thức (UTF-8 hỏng, frame > 16KB, lệnh lạ)
        C->>S: Frame lỗi / vượt giới hạn
        S-->>C: ERR | 001 / 002 / 005 / 006
        S--xC: Đóng riêng kết nối vi phạm (Server vẫn chạy bình thường)
    end
```

#### Kịch bản 3: Kịch bản mất kết nối giữa chừng — Chuyển trạng thái `DNF` và dọn phiên đúng một lần
```mermaid
sequenceDiagram
    participant A as Client A
    participant B as Client B
    participant S as Server (Coordinator + Heartbeat)

    Note over A,S: Cả hai đang trong trận RACING
    B--xS: Đóng app / Rớt mạng (EOF hoặc Heartbeat quá 30s)
    activate S
    Note right of S: Coordinator dọn phiên B đúng 1 lần
    S->>S: Đánh dấu B = DNF (PARTICIPANT_DNF)
    S-->>A: RACE snapshot (cập nhật B = DNF)
    deactivate S

    A->>S: FINISH (hoàn thành bài gõ)
    S-->>A: OK (rank 1)
    S-->>A: RESULT (A COMPLETED #1, B DNF) -> Trận kết thúc an toàn
```

---

## 3. Thiết kế hệ thống

<!-- fig-grid-2 -->
![Sơ đồ thành phần hệ thống VietType Race](docs/04-architecture/Diagrams/CP01_Components.png)
![Sơ đồ thực thể liên kết dữ liệu LTM15](docs/05-database/ERD/LTM15_Logical_ERD_v0.1.png)

### 3.1. Kiến trúc tổng thể các chương trình
Hệ thống tách làm 3 gói rõ ràng:
- `common/`: Hợp đồng dùng chung tuyệt đối giữa Server, Client và bộ test (`commands.py`, `constants.py`, `enums.py`, `error_codes.py`, `models.py`, `protocol.py`, `validators.py`, `text_utils.py`).
- `server/`: Ứng dụng máy chủ chịu trách nhiệm duy nhất về trạng thái phòng, đồng hồ đếm thời gian, chấm điểm, phân quyền và lưu trữ bền vững (`sqlite3` chuẩn mặc định hoặc `PostgreSQL 18` mở rộng).
- `client/`: Ứng dụng giao diện Desktop `Tkinter` tách biệt luồng UI chính và luồng I/O mạng; hỗ trợ CLI `--host`, `--port`, `--udp-port` và chế độ kiểm tra mạng headless `--selftest`.

```mermaid
flowchart LR
    C["Desktop Client (client/)"] <-->|"VTRP qua TCP 9012 / UDP 8012"| S["Server Single-Writer (server/)"]
    C --> COM["Hợp đồng chung (common/)"]
    S --> COM
    S <-->|"Async Worker / DbWriter"| DB[("SQLite3 mặc định / PostgreSQL 18 + data/texts/")]
```

### 3.2. Mô hình Server và lý do lựa chọn (Single-Writer Coordinator + Threading Queue)
Thay vì dùng khóa phân tán (`Lock`) chằng chịt trên từng đối tượng Room/Race/Session dễ gây deadlock khi nhiều luồng worker truy cập chéo lúc người chơi vào/ra phòng và kết thúc trận đồng thời, Server sử dụng **mô hình Single-Writer Coordinator**:
1. **Lớp I/O socket tách riêng (`ReceiveWorker` & `SendWorker` mỗi kết nối TCP):** Đọc/ghi socket blocking không làm nghẽn tiến trình chính; mỗi kết nối có hàng đợi gửi giới hạn dung lượng (`DEFAULT_SEND_QUEUE_CAPACITY = 100`) để `EventPublisher` cô lập và ngắt các client đọc quá chậm (*Slow-client isolation*).
2. **Hàng đợi đầu vào (`EventAdmission`):** Mọi sự kiện từ mạng (`CONNECTED`, `DISCONNECT`, `COMMAND`, `PROTOCOL_VIOLATION`), bộ đếm thời gian (`TIMER`), kết quả tác vụ nền (`WORKER_COMPLETED`) và kết quả lưu DB (`PERSISTENCE_COMPLETED`) đều đi qua hàng đợi FIFO thread-safe có gắn số thứ tự (`sequence`) và mốc thời gian `time.monotonic_ns()`.
3. **Một luồng sở hữu trạng thái (`ApplicationCoordinator`):** Luồng duy nhất đọc và cập nhật `SessionRegistry`, `RoomRegistry`, `RaceEngine`, `PracticeEngine`, `ProgressService`. Nhờ đó mọi phép chuyển trạng thái đều nguyên tử tự nhiên không cần khóa lồng nhau.
4. **Tách tác vụ chậm sang `BackgroundWorkerPool` và `DbWriter`:** Băm mật khẩu `PBKDF2`, truy vấn/ghi PostgreSQL và đọc/ghi tệp `data/texts/` chạy bất đồng bộ ở luồng nền rồi đẩy sự kiện hoàn tất ngược về `EventAdmission` để Coordinator trả lời Client.

### 3.3. Thiết kế dữ liệu ở Server & Cơ sở dữ liệu (SQLite mặc định / PostgreSQL mở rộng)
- **Trên RAM (trạng thái tức thời):** `SessionRegistry` (ánh xạ kết nối ↔ phiên ↔ người dùng), `RoomRegistry` (phòng chờ/đấu), `RaceEngine` (trạng thái người tham gia, mốc `GO`), `PracticeEngine`, và `ProgressService` (bộ đếm sliding window 5 gói/giây).
- **Lưu trữ bền vững (`sqlite3` chuẩn mặc định tại `data/db/viettype.db` + tùy chọn mở rộng `PostgreSQL 18` qua `--postgres-accounts` + tệp `data/texts/`):**
  - Nhằm tuân thủ tuyệt đối yêu cầu thư viện chuẩn Python ≥ 3.12 của đề tài, chế độ chạy mặc định (`--enable-guest` hoặc `--sqlite-accounts`) sử dụng `SqliteAccountRepository` và `SqliteRaceRepository` (`sqlite3` chuẩn, bảng `STRICT`, bật `PRAGMA foreign_keys = ON` và `WAL`) để lưu toàn bộ tài khoản, văn bản, trận đấu, kỷ lục qua các lần khởi động lại Server mà không cần Docker hay thư viện ngoài; cờ `--postgres-accounts` giữ nguyên khả năng chuyển sang **PostgreSQL 18** (`psycopg[binary]`) khi triển khai mở rộng.
  - `accounts`: Thông tin tài khoản (`username` unique chữ thường, `display_name`, `password_hash`, `password_salt`, `password_iterations`, `role`, `status`).
  - `typing_texts` & `typing_text_versions`: Phiên bản hóa bất biến (`version_no`), độ khó `EASY`/`MEDIUM`/`HARD`, file văn bản lưu rời trên đĩa tại `data/texts/` theo cơ chế ghi file tạm rồi atomic rename kèm mã kiểm tra toàn vẹn `SHA-256`.
  - `races` & `race_results`: Lưu thông tin trận đua nhiều người, hạng `1..8`, `correct_chars`, `duration_ns`, trạng thái `COMPLETED`/`DNF`.
  - `v_race_scores` *(View)* & `solo_results`: Tính WPM/Accuracy chuẩn hóa, cờ `eligible` (`>= 80%` accuracy mới được xét bảng xếp hạng tuần), và bảng riêng `solo_results` cho luyện tập cá nhân.
  - **So sánh xếp hạng không sai số dấu phẩy động:** Truy vấn `03_weekly_leaderboard_*.sql` dùng phép nhân chéo số nguyên 64-bit (`a.correct_chars * b.duration_ns > b.correct_chars * a.duration_ns`).

### 3.4. Thiết kế luồng Client & Giao diện Tkinter
- **Không chạm widget từ luồng phụ:** `ClientSendWorker` và `ClientReceiveWorker` chạy ở luồng nền; mọi gói phản hồi được khớp `req_id` qua `RequestTracker` (timeout mặc định `5.0s`), còn các sự kiện đẩy (`ROOM_UPDATE`, `RACE`, `GLOBAL_MESSAGE`, `PRIVATE_MESSAGE`, ...) đưa vào hàng đợi để UI Main Thread lấy định kỳ bằng `root.after(75, self._tick)` cập nhật giao diện an toàn.
- **Hệ thống giao diện đa chủ đề (`client/ui/theme.py`):** Hỗ trợ **4 chủ đề màu** (`light`, `dark`, `ocean`, `sunset`), dùng `WeakKeyDictionary` để cập nhật trực tiếp toàn bộ màn hình đang mở khi người dùng chọn trong dropdown **Giao diện:** và tự giải phóng tham chiếu qua `release_widget_refs()` khi đóng view để tránh rò rỉ bộ nhớ `StringVar`.
- **Cơ chế phân phối sự kiện đa observer (`ClientSession.add_event_observer`):** `LobbyController`, `PracticeController` và `ChatController` cùng đăng ký observer trên một kết nối `ClientSession` dùng chung, giúp việc `poll()` đồng thời từ nhiều màn hình không làm thất lạc thông điệp đẩy (`PRACTICE_*`, `ROOM_UPDATE`, `TEXT`, `GO`, `GLOBAL_MESSAGE`,...).

---

## 4. Cài đặt: Các chức năng chính và Cách giải quyết điểm khó

### 4.1. Tổng quan các phân hệ đã cài đặt
- **Kết nối, Xác thực & An toàn phiên (`connection/`, `auth/`, `server/business/auth/`):** UDP `DISCOVER/HERE` có retry 3 lần; bắt lỗi `ConnectionRefusedError`, `ConnectionResetError`, `TimeoutError`, `OSError` hiển thị thông báo tiếng Việt thân thiện; băm mật khẩu `hashlib.pbkdf2_hmac('sha256')` với salt `>= 16` byte.
- **Sảnh chờ, Phòng đua & Phòng riêng (`lobby/`, `room/`):** Lọc danh sách phòng theo tên/độ khó, phân trang, tạo phòng `PUBLIC`/`PRIVATE` có mật khẩu, tự động chuyển quyền chủ phòng khi chủ phòng thoát, đếm ngược tự động sau `30s` hoặc khi mọi người `READY`.
- **Chat trong phòng, Chat riêng & Chat chung (`chat/`, `server/runtime.py`):** Tích hợp `CHAT_ROOM`, `CHAT_PRIVATE` và nâng cấp mới `CHAT_GLOBAL` / `GLOBAL_MESSAGE` phát qua `Audience.PARTICIPANTS`. Giao diện `OnlineChatView` ghim sẵn kênh chat chung mặc định ngay đầu cột trái kèm bộ đếm tin chưa đọc `(X mới)` cho cả kênh chung lẫn từng người chơi.
- **Hồ sơ, Luyện tập đơn (kèm Ghost Racer & Phím sai), Bảng xếp hạng & Cổng Admin (`profile/`, `practice/`, `ranking/`, `admin/`):** Đầy đủ quản lý hồ sơ; Luyện tập đơn hiển thị đường đua 2 làn **Ghost Racer**, tích lũy **thống kê phím hay gõ sai theo phiên**, Bảng xếp hạng tuần, Kỷ lục, Lịch sử, Biểu đồ hiệu suất `PerformanceView` (Canvas), đường đua `RaceCanvas` tự co gọn/cuộn cho `4–8` người + `ResultView` báo ký tự sai sau trận, và Admin Portal 3 tab.

### Ảnh chụp giao diện chạy thực tế (Client Tkinter kết nối Server SQLite)

<!-- fig-grid-2 -->
![Hình 4.1: Kết nối Server & tự động tìm máy chủ LAN qua UDP Discovery](docs/11-report/screenshots/01_connection_udp.png)
![Hình 4.2: Danh sách trực tuyến, Kênh chat chung & Chat riêng có thông báo chưa đọc](docs/11-report/screenshots/02_online_global_private_chat.png)

<!-- fig-grid-2 -->
![Hình 4.3: Luyện tập đơn ở Dark Mode với đường đua Ghost Racer & tô màu NFC](docs/11-report/screenshots/03_practice_ghost_dark.png)
![Hình 4.4: Bảng xếp hạng tuần theo giờ Việt Nam và thẻ Top 3](docs/11-report/screenshots/04_leaderboard.png)

<!-- fig-grid-2 -->
![Hình 4.5: Đua nhiều người trực tiếp trên RaceCanvas & đối chiếu neo từ NFC](docs/11-report/screenshots/05_race_multiplayer_nfc.png)
![Hình 4.6: Cổng Quản trị Admin (quản lý kho văn bản có version & SHA-256)](docs/11-report/screenshots/06_admin_portal.png)

### 4.2. Giải pháp cho các "điểm khó" kỹ thuật của đề tài LTM15
1. **Kiểm soát băng thông đồng bộ tiến độ (`ProgressLimiter` + `ProgressService` + 200ms batch):**
   - Ở Client, `ProgressLimiter` gộp các thay đổi `correct_chars` liên tiếp trong cửa sổ `200 ms`, chỉ gửi `PROGRESS` khi số ký tự đúng thực sự thay đổi và giới hạn tối đa `5 gói/giây`. Nếu người chơi xóa ký tự làm số ký tự đúng quay lại giá trị cũ trước khi đến hạn flush thì hủy gói chờ.
   - Ở Server, `ProgressService` kiểm tra lại giới hạn `5/s` theo sliding window (vượt quá tự bỏ qua và log), đồng thời `Scheduler` chỉ phát `RACE` snapshot gom cho cả phòng mỗi `200 ms` thay vì phát từng gói đơn lẻ.
2. **Trọng tài thời gian và công bằng thứ hạng (`ScoringEngine` + `RaceEngine`):**
   - Server ghi mốc xuất phát bằng `time.monotonic_ns()` ngay lúc phát `GO` và đo `duration_ns` khi nhận `FINISH` hợp lệ (không tin đồng hồ máy Client).
   - Nếu hai thí sinh về đích gần như cùng lúc, thứ tự nhận trên luồng đơn `ApplicationCoordinator` quyết định thứ hạng dứt khoát; ai rớt mạng trước khi `FINISH` tự chuyển sang `DNF`.
3. **Chuẩn hóa tiếng Việt NFC và thuật toán so khớp neo theo từ (`common/text_utils.py`):**
   - Toàn bộ chuỗi mục tiêu và chuỗi người dùng gõ được chuẩn hóa `unicodedata.normalize("NFC", ...)` trước khi đối chiếu, khắc phục sai lệch giữa bộ gõ Telex/VNI xuất tổ hợp NFD vs dựng sẵn NFC.
   - **Cải tiến chống lệch dây chuyền (bao gồm cả thiếu/dư dấu cách):** Thay vì so từng chỉ mục tuyệt đối (làm đỏ toàn bộ đoạn văn phía sau nếu người chơi lỡ gõ thiếu/dư 1 chữ hoặc lỡ tay quên/thừa khoảng trắng), hàm `evaluate_typing_state()` sử dụng thuật toán quy hoạch động ghép từ `_align_word_sequences()` kết hợp căn chỉnh ký tự trong từng từ `_align_word()`: vừa gom dấu cách thừa liên tiếp, vừa tự nhận diện gộp 2 từ liền nhau khi quên 1 dấu cách (`merge_target`) hoặc tách đôi 1 từ khi bấm nhầm dấu cách vào giữa (`split_typed`), đồng thời trích xuất danh sách **ký tự hay gõ sai** (`extract_char_mistakes()`) sau khi nộp bài (tránh đếm nhầm lúc đang bỏ dấu Telex/VNI).
   - Điều kiện nộp bài cho phép hoàn thành khi gõ tới và hoàn tất từ cuối cùng (không bỏ sót từ, không dư từ ngoài lề, đạt ngưỡng độ dài tối thiểu `>= ceil(0.7 * total_chars)` và `<= total_chars + max(20, total_chars // 2)`), đồng thời tính Accuracy bằng `correct_chars / max(total_chars, len(typed_nfc))` ở cả Client lẫn Server để đảm bảo gõ thừa ký tự/khoảng trắng vẫn bị trừ `%` công bằng.
4. **Tính năng mở rộng trong Luyện tập đơn — Ghost Racer & Thống kê phím sai:**
   - Khi bật tùy chọn **Đua bóng ma** (`PRACTICE_START` với `with_ghost=True`), Server truy vấn bất đồng bộ kỷ lục cá nhân nhanh nhất của người chơi từ bảng `solo_results` (qua `BackgroundWorkerPool`, kết hợp cache RAM cho chế độ Guest/không DB) mà không chặn luồng `ApplicationCoordinator`, sau đó phát đường đua 2 làn (`Bạn` vs `Bóng ma`) trực tiếp trên `RaceCanvas` trong `PracticeView`.
   - Khi có `4–8` người chơi thi đấu cùng phòng, `RaceCanvas` tự động chuyển sang chế độ thu gọn + thanh cuộn dọc (`> 4` người) kết hợp bố cục `grid` cố định chiều cao `minsize` giúp khung `typing_input` và nút `Hoàn thành` không bao giờ bị ép bẹp trên màn hình laptop.

---

## 5. Kiểm thử và Kết quả

Hệ thống áp dụng kiểm thử tự động toàn diện bằng `unittest` kết hợp bộ kiểm thử black-box một lệnh `tests/blackbox_suite.py`:
- **Tổng hợp kết quả chạy thực tế trên nhánh hiện tại (tách từ `main` `5a5c6fd`):**
  - **Unit Tests (`tests/unit/` — 47 tệp):** **508/508 ca Đạt (OK)** (`0` lỗi, `0` failure — gồm kiểm thử `SqliteAccountRepository`/`SqliteRaceRepository`, cấu hình CLI Server & Client `--selftest`).
  - **Integration Tests (`tests/integration/` — 13 tệp nối socket TCP/UDP loopback thật):** **96 ca** (`84` ca không phụ thuộc PostgreSQL **Đạt 100%**, gồm test lưu trữ SQLite qua khởi động lại Server và test 2 người về đích đồng thời; `12` ca kết nối DB PostgreSQL thật trong `test_server_runtime.py` tự động `skip` khi không đặt `LTM15_TEST_POSTGRES_DSN`).
  - **Kiểm thử Schema & Query SQLite (`database/test_sqlite.py`):** **17/17 ca Đạt (OK)**.
  - **Bộ kiểm thử Black-box một lệnh (`tests/blackbox_suite.py --host 127.0.0.1 --port <PORT>`):** **17/17 ca Đạt (0 SAI)** với hẹn giờ `timeout` ở mọi lần đọc, tự in kết quả `[Đạt]`/`[SAI]` từng ca.

### Bảng các nhóm ca kiểm thử trọng tâm (rút trích tiêu biểu)

| Mã nhóm | Mô tả kịch bản kiểm thử | File kiểm thử | Kết quả |
|---|---|---|---|
| **TC-01** | Đóng khung VTRP 43 lệnh Client / 23 ServerMessage / 58 ErrorCode, strict JSON | `test_commands.py`, `test_protocol.py`, `test_validators.py` | Đạt |
| **TC-02** | Phòng thủ dữ liệu hỏng: UTF-8 lỗi, frame vượt `16,384B`, lệnh lạ, thiếu trường | `test_protocol.py`, `test_receive_worker.py`, `test_tcp_server.py` | Đạt (Server không dừng) |
| **TC-03** | Chuẩn hóa NFC vs NFD, ghép từ DP khi thiếu/dư ký tự & quên/thừa dấu cách, trích xuất phím sai | `test_scoring_and_progress.py` | Đạt |
| **TC-04** | Sai trình tự lệnh: `FINISH` trước `GO`, `READY` sai trạng thái, `INVALID_FINISH_LENGTH` | `test_authorization.py`, `test_race_lifecycle.py` | Đạt (trả `ERR\|3`, `ERR\|306`) |
| **TC-05** | Giới hạn tiến độ Client `ProgressLimiter` (`<= 5/s`) & gom `RACE` snapshot phía Server | `test_scoring_and_progress.py`, `test_race_lifecycle.py` | Đạt |
| **TC-06** | Ngắt kết nối giữa trận → chuyển `DNF`; 2 người về đích đồng thời (`threading.Barrier(2)`) xếp hạng `{1, 2}` không trùng | `test_race_lifecycle.py`, `test_application_lifecycle.py` | Đạt |
| **TC-07** | UDP Discovery `DISCOVER/HERE` tự retry khi mô phỏng mất gói | `test_udp_discovery.py`, `test_udp_discovery_retry.py` | Đạt |
| **TC-08** | Phân quyền `PLAYER`/`GUEST`/`ADMIN`, chat phòng / riêng / chung (`CHAT_GLOBAL`) | `test_authorization.py`, `test_chat_online_flow.py`, `test_admin_and_performance_flow.py` | Đạt |
| **TC-09** | Giao diện Tkinter: đổi 4 theme live, khóa paste, `RaceView` 4–8 người, `PracticeView` Ghost Racer & phím sai, `OnlineChatView` | `test_ui_theme.py`, `test_race_view.py`, `test_practice_engine.py`, `test_chat_and_online.py` | Đạt |
| **TC-10** | Luồng Luyện tập đơn end-to-end (đa observer trên `ClientSession`): lưu `solo_results`, Ghost Racer & `mistakes`; Client CLI `--selftest` | `test_practice_flow.py`, `test_client_cli.py` | Đạt (3/3 lần lặp) |
| **TC-11** | Lưu trữ SQLite chuẩn bền vững qua khởi động lại Server & Bộ kiểm thử black-box một lệnh (`BB-01..BB-17`) qua `--host`/`--port` | `test_sqlite_repositories.py`, `test_sqlite_and_blackbox.py`, `tests/blackbox_suite.py` | Đạt (17/17 Đạt) |

---

## 6. Thí nghiệm và Số liệu đo đạc

- **Môi trường chạy đo thực nghiệm (ghi nhận tại máy thử):**
  - **Hệ điều hành:** `Windows-11-10.0.26300-SP0`
  - **CPU:** `12` lõi logic (`os.cpu_count() == 12`)
  - **Phiên bản Python:** `3.12.10`
  - **Mạng đo tự động:** Loopback `127.0.0.1` *(khi test nhiều máy qua LAN/Tailscale có thể chạy lại cùng lệnh để cập nhật thêm bảng đối chứng qua mạng thật)*
- **Lệnh thực thi bộ thực nghiệm tự động:** `.\.venv\Scripts\python.exe -m experiments.run_all` (nguồn số liệu tại [`experiments/results/latest_summary.json`](experiments/results/latest_summary.json)).

### 6.1. Thí nghiệm 1 — Độ trễ khứ hồi TCP (RTT) và thông lượng (`tcp_rtt_benchmark.py`)

| Số Client đồng thời | Số request/client | Tổng request | Tổng thời gian (s) | Thông lượng (req/s) | RTT min (ms) | RTT mean (ms) | RTT p95 (ms) | RTT max (ms) |
|---|---|---|---|---|---|---|---|---|
| **1** | 15 | 15 | 0.3138 | 47.80 | 20.488 | 20.820 | 21.196 | 21.218 |
| **2** | 15 | 30 | 0.3141 | 95.50 | 20.391 | 20.796 | 21.274 | 21.538 |
| **4** | 15 | 60 | 0.3187 | 188.25 | 20.318 | 20.901 | 21.492 | 21.611 |

- **Nhận xét lý thuyết:** Khi tăng số client đồng thời từ 1 lên 4, độ trễ trung bình gần như không đổi (`20.820 ms` → `20.901 ms`, chênh chưa tới `0.1 ms`) nhờ mô hình `ReceiveWorker`/`SendWorker` đa luồng tách I/O song song với `ApplicationCoordinator`, giúp thông lượng tuyến tính từ `47.80` lên `188.25 req/s` mà không xuất hiện hiện tượng nghẽn cổ chai. *(Lưu ý: RTT nền ~20 ms trong bài đo phản ánh chu kỳ polling `20 ms` trong vòng lặp `poll()` của benchmark `ChatController._request`.)*

### 6.2. Thí nghiệm 2 — Độ tin cậy UDP Discovery khi mô phỏng mất gói (`udp_loss_experiment.py`)

| Tỷ lệ mất gói (`--loss`) | Số lần thử (`trials`) | Số lần tìm thấy Server | Tỷ lệ thành công | Thời gian trung bình (ms) |
|---|---|---|---|---|
| **0.00** (0%) | 4 | 4 | **100%** | 263.33 |
| **0.25** (25%) | 4 | 4 | **100%** | 518.08 |
| **0.50** (50%) | 4 | 4 | **100%** | 396.89 |

- **Nhận xét lý thuyết:** Dù UDP là giao thức không tin cậy và Server giả lập mất tới `50%` gói `HERE`, việc Client lặp lại tối đa `4` lần gửi `DISCOVER` (`1 + 3` retry) đã đẩy xác suất thành công lý thuyết lên `1 - 0.5^4 = 93.75%` (thực nghiệm `4/4 = 100%`), đánh đổi bằng việc thời gian trung bình tăng từ `263.33 ms` lên ~`397–518 ms` do phải chờ hết timeout trước khi gửi lại.

### 6.3. Thí nghiệm 3 — Đồng bộ tiến độ `PROGRESS` → `RACE` và độ lệch `GO` (`progress_sync_benchmark.py`)

| Số người chơi | Chu kỳ gom `RACE` (`interval_ms`) | Tổng gói `PROGRESS` gửi | Số snapshot `RACE` nhận được | Độ lệch `GO` (`go_skew_ms`) | Thời lượng đo (ms) |
|---|---|---|---|---|---|
| **2** | 100.0 ms | 10 | 8 | 0.250 | 590.26 |
| **2** | 200.0 ms *(mặc định)* | 10 | 8 | 0.425 | 951.26 |
| **8** | 100.0 ms | 40 | 32 | 5.692 | 931.22 |
| **8** | 200.0 ms *(mặc định)* | 40 | 32 | 6.745 | 1168.08 |

- **Nhận xét:** Ở quy mô tối đa **8 người chơi**, toàn bộ `40` lần gửi tiến độ được gom gọn còn trung bình `4` đợt broadcast `RACE`/phòng (`32` lượt nhận cộng dồn trên 8 client), giúp chặn trần tối đa `5 gói RACE/giây/phòng` dù có nhiều người gõ cùng lúc. Độ lệch thời điểm nhận `GO` giữa các client trên loopback đạt `0.250–0.425 ms` (2 người) và `5.692–6.745 ms` (8 người). Khi demo qua Tailscale trên 2–3 máy thật, nhóm có thể chạy thêm cùng benchmark hoặc `--selftest` để đối chiếu số liệu LAN/WAN thực tế.

---

## 7. Hướng dẫn cài đặt, mô phỏng mạng và chạy trên nhiều máy

### 7.1. Cài đặt và khởi chạy nhanh
1. **Chế độ chuẩn Python 3.12 (SQLite3 mặc định — không cần Docker hay cài thư viện ngoài):**
   ```powershell
   # Tạo môi trường Python 3.12 (tùy chọn) và chạy Server mặc định với SQLite3 tại data/db/viettype.db
   .\.venv\Scripts\python.exe -m server --port 9012 --udp-port 8012 --enable-guest
   ```
2. **Chế độ mở rộng PostgreSQL 18 (Docker Compose):** cài `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`, tạo `.env` từ `.env.example`, chạy `docker compose up -d --wait`, nạp 2 file SQL trong `database/postgresql/` rồi chạy Server kèm `--postgres-accounts`:
   ```powershell
   .\.venv\Scripts\python.exe -m server --port 9012 --udp-port 8012 --enable-guest --postgres-accounts
   ```
3. **Chạy Client GUI hoặc kiểm tra kết nối headless (`--selftest`):**
   ```powershell
   .\.venv\Scripts\python.exe -m client --host 127.0.0.1 --port 9012 --udp-port 8012
   .\.venv\Scripts\python.exe -m client --selftest --host 127.0.0.1 --port 9012
   ```

### 7.2. Kiểm tra và kết nối nhiều máy qua Tailscale (khác mạng Wi-Fi / Internet)
Trên cả máy Server và các máy Client đã cài Tailscale:
```powershell
# Kiểm tra trạng thái online và lấy địa chỉ IPv4 Tailscale (100.x.x.x)
tailscale status
tailscale ip -4
```
Trên máy Server mở cổng Windows Firewall (chạy PowerShell quyền Administrator):
```powershell
New-NetFirewallRule -DisplayName "VietTypeRace TCP 9012" -Direction Inbound -Protocol TCP -LocalPort 9012 -Action Allow
New-NetFirewallRule -DisplayName "VietTypeRace UDP 8012" -Direction Inbound -Protocol UDP -LocalPort 8012 -Action Allow
```
Trên máy Client kiểm tra kết nối trực tiếp tới IP Tailscale của Server rồi mới mở GUI nhập IP đó vào ô địa chỉ:
```powershell
tailscale ping <TAILSCALE_IP_SERVER>
Test-NetConnection -ComputerName <TAILSCALE_IP_SERVER> -Port 9012
```

### 7.3. Các lệnh mô phỏng mạng & chạy kiểm thử/thí nghiệm
```powershell
# 1. Mô phỏng Server mất 25% gói UDP Discovery trực tiếp khi demo
.\.venv\Scripts\python.exe -m server --port 9012 --udp-port 8012 --enable-guest --loss 0.25

# 2. Chạy toàn bộ bộ thực nghiệm mạng (TCP RTT, UDP Loss, Progress Sync)
.\.venv\Scripts\python.exe -m experiments.run_all

# 3. Mô phỏng lẻ mất 20% gói UDP Discovery (10 lần thử) hoặc đo 8 client TCP RTT
.\.venv\Scripts\python.exe -c "import json; from experiments.udp_loss_experiment import run_udp_loss_experiment; print(json.dumps(run_udp_loss_experiment(loss_rate=0.2, trials=10).to_dict(), indent=2))"
.\.venv\Scripts\python.exe -c "import json; from experiments.tcp_rtt_benchmark import run_tcp_rtt_benchmark; print(json.dumps(run_tcp_rtt_benchmark(clients=8, requests_per_client=20).to_dict(), indent=2))"

# 4. Chạy bộ kiểm thử black-box một lệnh (17 ca Đạt/SAI, nhận --host/--port, có timeout)
.\.venv\Scripts\python.exe -m tests.blackbox_suite --host 127.0.0.1 --port 9012

# 5. Chạy toàn bộ kiểm thử tự động (Unit + Integration + SQLite query)
.\.venv\Scripts\python.exe -m unittest discover -s tests/unit
.\.venv\Scripts\python.exe -m unittest discover -s tests/integration
.\.venv\Scripts\python.exe database/test_sqlite.py
```

---

## 8. Kết luận và Hướng phát triển

Đồ án **LTM15 — VietType Race** đã hoàn thành toàn bộ yêu cầu chung lẫn các yêu cầu đặc thù và điểm khó của đề tài: giao thức **VTRP v1.0** đầy đủ và chặt chẽ, máy chủ **Single-Writer Coordinator** chịu tải nhiều kết nối đồng thời không nghẽn luồng, chuẩn hóa **Unicode NFC** kết hợp thuật toán **ghép từ DP neo theo từ** (chịu lỗi thiếu/dư ký tự và thiếu/dư dấu cách), **ProgressLimiter** + gom `RACE` mỗi `200 ms`, xử lý rớt mạng `DNF` gọn gàng và lưu trữ bền vững mặc định qua **SQLite3 chuẩn** (cũng như tùy chọn mở rộng **PostgreSQL 18**). Ngoài ra, nhóm còn hoàn thiện đầy đủ các tính năng mở rộng gồm **Phòng riêng có mật khẩu**, **Luyện tập đơn**, **Đua với "bóng ma" (*Ghost Racer*) từ kỷ lục cá nhân**, **Thống kê phím/ký tự hay gõ sai**, **Chat chung + Chat riêng**, **Cổng Quản trị Admin**, **Thống kê hiệu suất**, và **Giao diện đa chủ đề (4 theme màu)** hỗ trợ responsive 4–8 người chơi.

Trong tương lai, hệ thống có thể mở rộng thêm việc lưu trữ thống kê lỗi từng phím dài hạn xuống PostgreSQL (theo bảng riêng qua lịch sử bài luyện tập), thêm chế độ phát lại quỹ đạo từng từ cho Ghost Racer, và đóng gói thành tệp thực thi `.exe` độc lập bằng PyInstaller để người dùng cuối cài đặt thuận tiện hơn.

---

## Phụ lục

### Phụ lục A. Bảng phân công công việc và % đóng góp của 5 thành viên

| Thành viên | Nhánh Git / PR | Nhiệm vụ chính phụ trách (Từ Giao thức → Server → Giao diện → Kiểm thử) | % Đóng góp |
|---|---|---|---|
| **Nguyên** | `feature_branch_Nguyen` (`#1`, `#2`) | Hạ tầng Docker, đặc tả & lõi giao thức VTRP `common/`, tầng mạng TCP/UDP, lõi Single-Writer `server/application/`, xác thực & kết nối ban đầu, giao diện Kết nối & Đăng nhập, unit & integration tests nền tảng | **20%** |
| **Hằng** | `feature_branch_Hang` (`#3`) | Schema SQL PostgreSQL/SQLite, chuẩn hóa NFC `text_utils`, nghiệp vụ Lobby/Room/Race/Progress/Scoring/Scheduler, `DbWriter` & Repositories, giao diện Sảnh chờ/Phòng/`RaceCanvas`/Kết quả/Xếp hạng/Lịch sử/Kỷ lục & kiểm thử liên quan | **20%** |
| **Huyền** | `feature_branch_Huyen` (`#4`) | Nghiệp vụ & DB cho Hồ sơ cá nhân (`GET/UPDATE_PROFILE`, `CHANGE_PASSWORD`) và Chế độ Luyện tập đơn (`PracticeEngine`, `solo_results`), giao diện `ProfileView` & `PracticeView`, test `test_practice_engine.py` & `test_practice_flow.py` | **20%** |
| **My** | `feature_branch_My` (`#5`) | Danh sách trực tuyến & Chat thời gian thực (`LIST_ONLINE`, `ONLINE_UPDATE`, `CHAT_ROOM`, `CHAT_PRIVATE`, `OnlineChatView`), bộ thực nghiệm mạng `experiments/` (TCP RTT, UDP Loss, Progress Sync), test chat & thực nghiệm | **20%** |
| **Trang** | `feature_branch_Trang` (`#6`) | Cổng quản trị Admin (quản lý văn bản versioning + SHA-256, khóa/mở tài khoản, thống kê hệ thống) và Thống kê Hiệu suất người chơi (`GET_PERFORMANCE`, `PerformanceView`), `AdminView`, test admin & hiệu suất | **20%** |
| *Tổng hợp & nâng cấp sau tích hợp* | `feat/word-aligned-typing`, `feat/global-chat`, `feat/weak-keys-and-ghost`, `fix/review-gaps`, `feat/sqlite-blackbox-report` | Giao diện 4 theme, ghép từ DP, Chat chung (`CHAT_GLOBAL`), Phím sai & Ghost Racer, đa observer `ClientSession`, CLI `--selftest`, adapter SQLite3 mặc định & bộ kiểm thử black-box 17 ca | **Tổng 100%** |

### Phụ lục B. Thông tin mã nguồn Git & Khai báo sử dụng công cụ AI
- **Kho lưu trữ GitHub:** `https://github.com/baonguyenmh2021-cpu/ltm15-viettype-race`
- **Các nhánh & mốc commit chính trên `main`:**
  - `main`: đã hợp nhất 6 PR từ `develop`, PR `#8` (`57713e7`) và **PR `#9` (`5a5c6fd` — `fix/review-gaps` `9b93df9`)**; tiếp nối bởi nhánh `feat/sqlite-blackbox-report` (bổ sung SQLite3 mặc định, `tests/blackbox_suite.py` và xuất báo cáo PDF).
  - Các nhánh thành phần: `develop`, `feat/word-aligned-typing` (`1ea484a`), `feat/global-chat` (`741673f`), `feat/weak-keys-and-ghost` (`c08ca2a`).
- **Khai báo sử dụng AI (theo quy định mục 5 & 7.1 đề bài):**
  - Nhóm sử dụng trợ lý AI lập trình (Antigravity / LLM hỗ trợ rà soát mã nguồn) trong các khâu: rà soát tuân thủ Rubric R3.1, gợi ý cấu trúc hóa unit/integration test và bộ kiểm thử black-box, hỗ trợ tối ưu bố cục giao diện Tkinter đa chủ đề và chuẩn hóa trình bày báo cáo Markdown/PDF.
  - Toàn bộ mã nguồn, giao thức VTRP, thuật toán so khớp tiếng Việt NFC, tầng mạng bất đồng bộ, lưu trữ SQLite/PostgreSQL và kịch bản thực nghiệm đều đã được các thành viên trong nhóm đọc hiểu, chạy kiểm thử trực tiếp trên máy thật và sẵn sàng giải thích, chỉnh sửa khi bảo vệ vấn đáp.
