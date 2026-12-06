# LTM15 – Database Design v1.0 (draft)

## Lựa chọn DB
SQLite là phương án tuân thủ đề (Python stdlib). PostgreSQL là phương án mong muốn, cần giảng viên chấp thuận Psycopg trước khi dùng cho phần bắt buộc. Không triển khai song song hai DB. Bản SQL PostgreSQL chưa chạy trên PostgreSQL thật.

## Nội dung và thứ tự chạy
- `01_schema_*`: 5 bảng chính, khóa, index và view v_race_scores. Chạy một lần trong DB trống; không DROP dữ liệu.
- `02_solo_optional_*`: chỉ chạy khi triển khai UC-35 (P2).
- `03_weekly_leaderboard_*`: một kết quả tốt nhất mỗi Player; xếp hạng chính xác bằng nhân chéo số nguyên. Khoảng [start,end), phân trang. PostgreSQL dùng giá trị minh họa chỉnh trực tiếp trong pgAdmin; SQLite dùng tham số named binding. Ứng dụng thật bắt buộc bind tham số, xác định account từ session. Nếu page rỗng, cần truy vấn count riêng từ CTE best trong cùng read transaction để trả total chính xác; count trong query chỉ hiện trên các dòng trả về.
- `04_personal_record_*`: kỷ lục cá nhân mọi thời điểm. Nếu cần lọc difficulty, thêm điều kiện vào candidates trước khi chọn best.
- `05_history_*`: lịch sử kể cả DNF, sắp xếp theo ended_at và result_id. Lọc status (nếu có) trước LIMIT; lấy total riêng trong cùng read transaction.
- `test_sqlite.py`, `test_results.txt`: test schema/truy vấn SQLite trên DB tạm trong RAM. Chạy `py -3.12 test_sqlite.py` từ thư mục này. Không cần tạo DB hoặc cài package.

## PostgreSQL qua pgAdmin 4
Sau khi được duyệt: tạo database `ltm15_viettype_race` mới, mở Query Tool đúng database, mở `01_schema_postgresql.sql`, Execute. Chỉ chạy 02 nếu thực hiện P2. Không chạy lại schema trên database đã có bảng. Không kèm tài khoản/mật khẩu seed; tạo Admin bằng công cụ local băm PBKDF2 khi triển khai. Không lưu credentials lên Git.

## SQLite
SQLite >= 3.37 (STRICT). Kiểm tra `py -3.12 -c "import sqlite3; print(sqlite3.sqlite_version)"`. Mỗi connection phải bật `PRAGMA foreign_keys=ON` trước transaction. UTC timestamp luôn dùng ISO 8601 với 6 số lẻ và Z, ví dụ 2026-11-30T01:00:00.000000Z; không trộn định dạng. UUID dạng chuỗi chuẩn do Server sinh. Chạy schema bằng sqlite3 executescript trong DB trống; script tự mở/commit transaction. Khi lỗi, rollback rồi đóng connection. SQLite dùng INTEGER PRIMARY KEY, không cấp ID thủ công trong ứng dụng. PostgreSQL dùng identity.

## Invariants do Service/transaction chịu trách nhiệm
- username ASCII chữ thường theo quy tắc đề xuất; nickname không trùng tài khoản/phiên; quyền Admin/Player; không nhận role/id từ client. Hash PBKDF2-HMAC-SHA256 32 byte, salt >=16 byte; work factor cấu hình và kiểm thử, giá trị trong test chỉ là fixture.
- Kiểm tra UUID, timestamp UTC chuẩn, title và path tương đối an toàn, SHA256 đúng bytes file UTF-8 NFC, không ghi đè version đã dùng; DBML chưa chứa mọi CHECK/INDEX bổ sung của physical schema.
- Chọn version mới nhất của text ACTIVE; chuẩn bị snapshot trước countdown, kiểm tra lại khi áp dụng; không đọc file trên Coordinator. Version immutable, transaction ghi metadata và version. File atomic rename trước commit, orphan cleanup sau rollback/crash; không xóa file nếu chưa xác định kết quả commit.
- Race lưu khi có >=1 Player result (đề xuất); tất cả Player results của trận được lưu cùng một transaction. Kiểm tra correct_chars <= char_count, rank <= participant_count, account role PLAYER, số result <= participant_count, không lưu Guest. Không đổi rank khi Guest không lưu. Không sửa kết quả đã kết thúc. Cột giờ lịch chỉ phục vụ lịch sử; duration_ns là monotonic server, không suy ra từ wall clock. Thời gian FINISH nằm trong tuần theo giờ lịch server; nếu clock bị chỉnh, ghi log và không tự chế điểm.
- Retry hữu hạn chỉ với lỗi tạm thời. Unique không tự chứng minh idempotency: so sánh toàn bộ payload chuẩn hóa đã commit. Nếu khác, rollback và báo conflict. Không dùng upsert ghi đè. SAVE_STATUS chỉ SAVED sau khi commit/xác minh cùng job.
- Không tạo history cho trận CANCELLED trước GO, không lưu kết quả Guest hay chat/progress. Solo tách khỏi leaderboard. Không dùng số đã làm tròn để xếp hạng; phép nhân chéo trong giới hạn BIGINT. Exact query có chi phí so sánh cặp; benchmark trên dữ liệu thực, nếu lớn cân nhắc chọn best qua Python Fraction hoặc cache có invalidation. Tie-break thời điểm FINISH sớm hơn rồi result_id, week Monday (chờ chốt).

## Chưa nghiệm thu
17 test SQLite là test cục bộ schema/query, không thay thế >=15 test mạng và hai thí nghiệm đề yêu cầu. PostgreSQL chưa chạy; Service validation, file consistency, concurrency, actual persistence/restart chưa tích hợp. Mã lỗi Bài tập 7, lựa chọn DB, DEC-39–130 và đề xuất mới cần xác nhận. Không có thay đổi repo từ đây.
