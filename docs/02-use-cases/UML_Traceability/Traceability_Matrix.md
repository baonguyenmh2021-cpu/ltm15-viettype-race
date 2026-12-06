# LTM15 — Ma trận truy vết yêu cầu (03.8)

Nguồn: SRS v1.0, 79 FR; danh mục UC-01–35 đã đặc tả trong bài 03. DEC-01–38 đã chốt; DEC-39–68 chưa chốt. Mã AT là ca nghiệm thu dự kiến, không phải test đã chạy. BR là các quy tắc trọng tâm, không phải toàn bộ quy tắc áp dụng. Dấu —: dùng NFR/TC thay vì BR riêng.

| FR | Yêu cầu theo SRS | Ưu tiên | UC | BR trọng tâm | Ca nghiệm thu dự kiến |
|---|---|---|---|---|---|
| FR-001 | Khởi động TCP Server. | P0 | UC-01 | — | AT-001: Khởi động với port trống → TCP listener hoạt động |
| FR-002 | Client kết nối bằng IP và port. | P0 | UC-02 | — | AT-002: Kết nối IP/port đúng và sai → kết nối hoặc lỗi rõ |
| FR-003 | Tự động tìm server bằng UDP Broadcast; hỗ trợ thử lại và nhập IP. | P0 | UC-02 | — | AT-003: UDP HERE thành công; không có HERE → thử lại và nhập IP |
| FR-004 | Phục vụ nhiều client đồng thời, mặc định giới hạn 50. | P0 | UC-01 | — | AT-004: 8 client song song; cấu hình giới hạn → từ chối client vượt giới hạn |
| FR-005 | Phát hiện mất kết nối qua socket và heartbeat. | P0 | UC-01, UC-06, UC-14, UC-17 | 64,69 | AT-005: Mất mạng/heartbeat timeout → dọn phiên |
| FR-006 | Ngắt kết nối an toàn, dọn phiên đúng một lần. | P0 | UC-06 | 02,05,14,19–20,63–69 | AT-006: QUIT và EOF đồng thời → dọn đúng một lần |
| FR-007 | Đăng ký tài khoản. | P1 | UC-03 | 01,03 | AT-007: Đăng ký trùng username → chỉ một tài khoản |
| FR-008 | Đăng nhập tài khoản (phương thức xác thực nhóm chọn). | P0 | UC-04 | 01–05 | AT-008: Mật khẩu đúng/sai → phiên hợp lệ hoặc từ chối |
| FR-009 | Thiết lập phiên Guest bằng nickname hợp lệ. | P1 | UC-05 | 01–08 | AT-009: Guest nickname trùng online/tài khoản → từ chối |
| FR-010 | Đăng xuất/QUIT. | P0 | UC-06 | 02,05 | AT-010: QUIT → phiên bị giải phóng |
| FR-011 | Kiểm tra tên và phiên trùng lặp. | P0 | UC-03, UC-04, UC-05, UC-07 | 03–05 | AT-011: Hai phiên cùng username → chỉ một được chấp nhận |
| FR-012 | Kiểm tra quyền theo vai trò tại server. | P0 | UC-04, UC-05, UC-11, UC-12, UC-15, UC-27, UC-28, UC-29, UC-30, UC-31, UC-32 | 01–02,09,18,86 | AT-012: Player gọi API quản trị → từ chối |
| FR-013 | Đổi mật khẩu. | P2 | UC-08 | 02 | AT-013: Đổi mật khẩu → mật khẩu cũ không còn hợp lệ |
| FR-014 | Xem hồ sơ cá nhân. | P1 | UC-07 | 02 | AT-014: Player chỉ đọc hồ sơ chính mình |
| FR-015 | Cập nhật tên hiển thị. | P2 | UC-07 | 04 | AT-015: Đổi tên trùng → không cập nhật |
| FR-016 | Xem danh sách người dùng trực tuyến. | P0 | UC-09 | 02,04–05 | AT-016: Ngắt kết nối → tên biến mất khỏi online list |
| FR-017 | Xem danh sách phòng đua. | P1 | UC-10 | 02 | AT-017: Lobby rỗng/có phòng → hiển thị đúng |
| FR-018 | Xem thông tin và trạng thái phòng. | P1 | UC-10 | 10–17 | AT-018: Phòng đầy hoặc RACING → trạng thái đúng |
| FR-019 | Tìm phòng theo tên hoặc mã. | P2 | UC-10 | 02 | AT-019: Tìm theo mã/tên → kết quả phù hợp |
| FR-020 | Lọc phòng theo độ khó. | P2 | UC-10 | 18 | AT-020: Lọc Easy → chỉ phòng Easy |
| FR-021 | Tạo phòng công khai; chọn sức chứa 2–8 người. | P0 | UC-11 | 10–15,18,21 | AT-021: CREATE sức chứa 2,8 thành công; 1,9 từ chối |
| FR-022 | Tạo phòng riêng có mật khẩu. | P1 | UC-11 | 10–14,16 | AT-022: PRIVATE thiếu mật khẩu → từ chối |
| FR-023 | Tham gia phòng đua hợp lệ. | P0 | UC-12 | 12–17,21,26 | AT-023: Hai JOIN tranh chỗ cuối → chỉ một thành công |
| FR-024 | Rời phòng. | P0 | UC-14 | 14,19–22,27,63–69 | AT-024: LEAVE → không còn là thành viên |
| FR-025 | Xem danh sách thành viên trong phòng. | P0 | UC-12, UC-13 | 10–13,19 | AT-025: JOIN/LEAVE → danh sách nhất quán |
| FR-026 | Chủ phòng thiết lập độ khó khi WAITING. | P1 | UC-11, UC-15 | 18,28 | AT-026: Không phải chủ phòng đổi độ khó → từ chối |
| FR-027 | Thiết lập trạng thái READY. | P0 | UC-16 | 21–25,31–33 | AT-027: READY lặp → không ghi nhận trùng |
| FR-028 | Chuyển quyền chủ phòng theo thứ tự gia nhập. | P1 | UC-14 | 19 | AT-028: Chủ phòng rời → người vào sớm nhất tiếp quản |
| FR-029 | Tự đóng phòng khi không còn thành viên. | P1 | UC-14 | 20 | AT-029: Người cuối rời → đóng phòng |
| FR-030 | Tự động bắt đầu khi đủ người và tất cả READY. | P0 | UC-16, UC-17 | 12,23,25,33 | AT-030: Tất cả READY → một COUNTDOWN |
| FR-031 | Tự bắt đầu khi hết 30 giây và vẫn đủ người. | P0 | UC-16, UC-17 | 21–25 | AT-031: 30 giây với ≥2 người → bắt đầu; dưới 2 → không |
| FR-032 | Server chọn ngẫu nhiên đoạn văn; lọc theo độ khó đã chọn. | P0/P1 | UC-17, UC-33 | 28–29,88,95 | AT-032: Chọn đúng độ khó; không có text → báo lỗi |
| FR-033 | Gửi cùng đoạn văn cho mọi người chơi. | P0 | UC-17 | 29 | AT-033: Các client nhận cùng nội dung và phiên bản |
| FR-034 | Đếm ngược đồng loạt 3–2–1. | P0 | UC-17 | 25–27,31–33 | AT-034: Countdown 3–2–1, không nhập trước GO |
| FR-035 | Phát GO và ghi mốc thời gian tại server. | P0 | UC-17 | 30,53 | AT-035: GO một lần và có mốc monotonic |
| FR-036 | Kết thúc khi mọi người đã có trạng thái cuối hoặc hết 180 giây. | P0 | UC-19 | 65,67–68 | AT-036: Tất cả kết thúc hoặc 180s → FINISHED |
| FR-037 | Xử lý bỏ cuộc và mất kết nối thành DNF trước FINISH. | P0 | UC-06, UC-14, UC-17, UC-19 | 63–69 | AT-037: Mất kết nối trước/sau FINISH → DNF/giữ COMPLETED |
| FR-038 | Chủ phòng yêu cầu chơi lại, tạo race mới. | P1 | UC-20 | 35 | AT-038: Play Again → race mới, giữ phòng |
| FR-039 | Hiển thị đoạn văn tiếng Việt. | P0 | UC-17, UC-33 | 29,36 | AT-039: Hiển thị tiếng Việt có dấu đúng |
| FR-040 | Nhập tiếng Việt có dấu. | P0 | UC-17, UC-34 | 30,36–42 | AT-040: Nhập Telex/VNI → chuỗi tiếng Việt hợp lệ |
| FR-041 | Kiểm tra ký tự đúng/sai theo vị trí. | P0 | UC-17, UC-34 | 36–38 | AT-041: So sánh từng vị trí, phân biệt hoa/thường và dấu |
| FR-042 | Tô màu ký tự đúng xanh, sai đỏ. | P0 | UC-17, UC-34 | 39–40 | AT-042: Ký tự đúng xanh, sai đỏ |
| FR-043 | Chuẩn hóa Unicode NFC cả hai phía. | P0 | UC-17, UC-18, UC-28, UC-29, UC-34 | 36 | AT-043: NFC/NFD tương đương → cùng kết quả |
| FR-044 | Xác định số ký tự đúng theo vị trí. | P0 | UC-17, UC-18, UC-34 | 37–38,47 | AT-044: Sửa nội dung → số đúng có thể giảm |
| FR-045 | Chặn thao tác dán ở GUI chính thức khi thi đấu. | P1 | UC-17 | 30,41–44 | AT-045: Paste qua GUI chính thức → bị chặn |
| FR-046 | Chỉ gửi PROGRESS khi tiến độ thay đổi. | P0 | UC-17 | 45 | AT-046: Không đổi số đúng → không gửi PROGRESS |
| FR-047 | Giới hạn tối đa 5 PROGRESS/giây/client; bỏ qua vượt mức và log. | P0 | UC-17 | 46 | AT-047: Gửi >5/s → bỏ bản tin vượt mức, log |
| FR-048 | Server gom tiến độ mỗi 200 ms. | P0 | UC-17 | 48 | AT-048: Lấy mẫu chu kỳ 200 ms và đếm RACE |
| FR-049 | Broadcast RACE tới đúng thành viên phòng. | P0 | UC-17 | 49 | AT-049: Hai phòng → không lẫn dữ liệu RACE |
| FR-050 | Cập nhật xe bằng Canvas; đưa xe tới đích khi FINISH hợp lệ. | P0 | UC-17, UC-18 | 39,45–52,62 | AT-050: FINISH với Accuracy <100% → xe vẫn về đích |
| FR-051 | Server ghi nhận thời điểm GO bằng monotonic. | P0 | UC-17, UC-18 | 53 | AT-051: Mốc GO do server đo, không tin client |
| FR-052 | Tiếp nhận và kiểm tra FINISH đúng trạng thái, đủ độ dài, đúng hạn. | P0 | UC-18 | 34,43–44,54–56 | AT-052: FINISH trước GO/thiếu độ dài/quá hạn → từ chối |
| FR-053 | Tính thời gian hoàn thành từ mốc server. | P0 | UC-18 | 53–55 | AT-053: FINISH hợp lệ → thời lượng bằng chênh mốc server |
| FR-054 | Tính WPM từ số ký tự đúng theo DEC-17. | P0 | UC-18, UC-34 | 57 | AT-054: C=235,T=45s → WPM 62,67 |
| FR-055 | Tính Accuracy từ nội dung cuối cùng theo DEC-13. | P0 | UC-18, UC-34 | 58 | AT-055: C=235,L=250 → Accuracy 94% |
| FR-056 | Xác định thứ hạng theo thứ tự tiếp nhận FINISH hợp lệ. | P0 | UC-18 | 59–60 | AT-056: Hai FINISH gần đồng thời → đúng thứ tự, không trùng hạng |
| FR-057 | Công bố kết quả gồm hạng, WPM, Accuracy và DNF. | P0 | UC-19 | 62–69 | AT-057: RESULT có COMPLETED/DNF; DNF không có hạng |
| FR-058 | Chat phòng trước và sau khi đua. | P0 | UC-21 | 70–72,74–76 | AT-058: Chat WAITING/FINISHED thành công |
| FR-059 | Chat riêng giữa người dùng ngoài trạng thái đang đua. | P0 | UC-22 | 70,73–76 | AT-059: Người gửi/nhận đang đua → chat riêng bị từ chối |
| FR-060 | Thông báo thành viên vào và rời phòng. | P0 | UC-12, UC-14, UC-21 | 19–20,72 | AT-060: JOIN/LEAVE → thông báo đúng phòng |
| FR-061 | Khóa chat phòng trong lúc đua; khóa gửi/nhận chat riêng theo DEC-24. | P1 | UC-21, UC-22 | 71,73 | AT-061: Chat RACING → bị chặn |
| FR-062 | Lưu kết quả COMPLETED và DNF của Player. | P0 | UC-19, UC-23 | 77–78 | AT-062: Lưu COMPLETED/DNF Player; Guest không lưu danh tính |
| FR-063 | Xem lịch sử thi đấu cá nhân. | P1 | UC-23 | 77 | AT-063: Player chỉ xem lịch sử mình |
| FR-064 | Xem kỷ lục cá nhân; chỉ xét FINISH đủ 80% Accuracy. | P0 | UC-24 | 79–80,85 | AT-064: Accuracy 79% loại; 80% đủ ngưỡng kỷ lục |
| FR-065 | Xem xếp hạng tuần; chỉ kết quả đủ điều kiện. | P0 | UC-25 | 78–85 | AT-065: Một Player một kết quả; hòa WPM xét Accuracy |
| FR-066 | Xem chi tiết kết quả trận. | P1 | UC-23 | 77,92 | AT-066: Chi tiết trận tham chiếu đúng phiên bản đoạn văn |
| FR-067 | Thống kê sự tiến bộ cá nhân. | P2 | UC-26 | 77–80 | AT-067: Không có dữ liệu → không chia cho 0 |
| FR-068 | Xem danh sách đoạn văn. | P0 | UC-27 | 09,86 | AT-068: Admin xem metadata; Player bị từ chối |
| FR-069 | Thêm đoạn văn tiếng Việt hợp lệ, lưu nội dung UTF-8. | P0 | UC-28 | 86–88 | AT-069: Tạo text hợp lệ; lỗi tệp/DB không báo thành công |
| FR-070 | Chỉnh sửa bằng cách tạo phiên bản mới. | P1 | UC-29 | 91–92 | AT-070: Sửa text đang dùng → trận cũ không đổi |
| FR-071 | Ngừng sử dụng đoạn văn, bảo toàn lịch sử. | P1 | UC-30 | 89–90 | AT-071: INACTIVE → không chọn trận mới, lịch sử còn |
| FR-072 | Phân loại độ khó theo số ký tự sau NFC. | P1 | UC-28, UC-29 | 88 | AT-072: Biên 50,100,101,250,251,500 NFC → đúng độ khó |
| FR-073 | Xem thống kê nghiệp vụ (P0) và số liệu mạng (P1). | P0/P1 | UC-31 | 09 | AT-073: Admin thấy thống kê nghiệp vụ/mạng từ số liệu thật |
| FR-074 | Khóa hoặc mở khóa tài khoản. | P2 | UC-32 | 09 | AT-074: Khóa/mở tài khoản → kiểm tra đăng nhập (P2) |
| FR-075 | Bắt đầu luyện tập một mình, server cấp đoạn văn. | P1 | UC-33 | 93–95 | AT-075: Solo một người, không tạo phòng multiplayer |
| FR-076 | Chọn độ khó luyện tập. | P1 | UC-33 | 95 | AT-076: Chọn độ khó → server cấp text phù hợp |
| FR-077 | Server tính WPM, Accuracy. | P1 | UC-34 | 96 | AT-077: Server tính điểm Solo từ nội dung và thời gian |
| FR-078 | Client theo dõi và thống kê ký tự hay gõ sai. | P1 | UC-34 | 97 | AT-078: Gõ sai rồi sửa → thống kê lỗi khác Accuracy cuối |
| FR-079 | Xem lịch sử luyện tập của Player; không lưu Guest. | P2 | UC-35 | 98–100 | AT-079: Player xem lịch sử Solo riêng; Guest bị từ chối (P2) |

## Rà soát theo UC

| UC | Tên | FR truy vết |
|---|---|---|
| UC-01 | Vận hành server | FR-001, FR-004, FR-005 |
| UC-02 | Kết nối server | FR-002, FR-003 |
| UC-03 | Đăng ký tài khoản | FR-007, FR-011 |
| UC-04 | Đăng nhập | FR-008, FR-011, FR-012 |
| UC-05 | Tham gia bằng Guest | FR-009, FR-011, FR-012 |
| UC-06 | Đăng xuất và ngắt kết nối | FR-005, FR-006, FR-010, FR-037 |
| UC-07 | Quản lý hồ sơ cá nhân | FR-011, FR-014, FR-015 |
| UC-08 | Đổi mật khẩu (P2) | FR-013 |
| UC-09 | Xem người dùng trực tuyến | FR-016 |
| UC-10 | Xem và tìm kiếm phòng | FR-017, FR-018, FR-019, FR-020 |
| UC-11 | Tạo phòng đua | FR-012, FR-021, FR-022, FR-026 |
| UC-12 | Tham gia phòng đua | FR-012, FR-023, FR-025, FR-060 |
| UC-13 | Xem thông tin phòng | FR-025 |
| UC-14 | Rời phòng đua | FR-005, FR-024, FR-028, FR-029, FR-037, FR-060 |
| UC-15 | Thiết lập độ khó | FR-012, FR-026 |
| UC-16 | Báo sẵn sàng | FR-027, FR-030, FR-031 |
| UC-17 | Tham gia thi đấu | FR-005, FR-030, FR-031, FR-032, FR-033, FR-034, FR-035, FR-037, FR-039, FR-040, FR-041, FR-042, FR-043, FR-044, FR-045, FR-046, FR-047, FR-048, FR-049, FR-050, FR-051 |
| UC-18 | Hoàn thành cuộc đua | FR-043, FR-044, FR-050, FR-051, FR-052, FR-053, FR-054, FR-055, FR-056 |
| UC-19 | Xem kết quả cuộc đua | FR-036, FR-037, FR-057, FR-062 |
| UC-20 | Yêu cầu chơi lại | FR-038 |
| UC-21 | Chat trong phòng | FR-058, FR-060, FR-061 |
| UC-22 | Chat riêng | FR-059, FR-061 |
| UC-23 | Xem lịch sử và chi tiết trận | FR-062, FR-063, FR-066 |
| UC-24 | Xem kỷ lục cá nhân | FR-064 |
| UC-25 | Xem bảng xếp hạng tuần | FR-065 |
| UC-26 | Xem biểu đồ tiến bộ (P2) | FR-067 |
| UC-27 | Xem kho đoạn văn | FR-012, FR-068 |
| UC-28 | Thêm đoạn văn | FR-012, FR-043, FR-069, FR-072 |
| UC-29 | Chỉnh sửa đoạn văn | FR-012, FR-043, FR-070, FR-072 |
| UC-30 | Ngừng sử dụng đoạn văn | FR-012, FR-071 |
| UC-31 | Xem thống kê hệ thống | FR-012, FR-073 |
| UC-32 | Khóa và mở khóa tài khoản (P2) | FR-012, FR-074 |
| UC-33 | Bắt đầu luyện tập | FR-032, FR-039, FR-075, FR-076 |
| UC-34 | Hoàn thành luyện tập | FR-040, FR-041, FR-042, FR-043, FR-044, FR-054, FR-055, FR-077, FR-078 |
| UC-35 | Xem lịch sử luyện tập (P2) | FR-079 |

## Kiểm thử phi chức năng bổ sung (chưa chạy)

- AT-N01: TCP split/coalesced, UTF-8 chia byte (NFR-25).
- AT-N02: Client chậm, Queue giới hạn, không chặn phòng khác (NFR-18).
- AT-N03: GUI cập nhật main thread, chạy --selftest không cần display (NFR-06,48).
- EXP-01: 8 người, so sánh message/s thực đo khi không giới hạn và giới hạn 5/s; ghi riêng ingress/egress.
- EXP-02: Đo độ lệch GO giữa máy thực, đồng bộ/ước lượng lệch đồng hồ và báo sai số.
- AT-N04: Chạy ít nhất 15 test tự động; demo ≥3 người, ≥2 máy thực (NFR-46,49,50).
- AT-N05: Restart chỉ khôi phục dữ liệu đã commit; không phục hồi phòng/phiên.
- AT-N06: Kiểm tra tái sử dụng mã bài tập nhóm và driver/lưu trữ được giảng viên cho phép.