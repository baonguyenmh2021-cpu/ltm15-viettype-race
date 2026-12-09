"""Active Vietnamese NFC text selection for races."""

import random
from collections.abc import Collection, Sequence
from uuid import NAMESPACE_DNS, uuid5

from common.enums import Difficulty
from server.business.race.models import TextPassage


_DEFAULT_RAW_PASSAGES: tuple[tuple[str, Difficulty, str, str], ...] = (
    (
        str(uuid5(NAMESPACE_DNS, "ltm15.viettype.text.1.v1")),
        Difficulty.EASY,
        "Phố cổ buổi sáng",
        "Buổi sáng trên phố cổ thật trong lành, nắng nhẹ chiếu qua từng hàng cây xanh mát.",
    ),
    (
        str(uuid5(NAMESPACE_DNS, "ltm15.viettype.text.2.v1")),
        Difficulty.EASY,
        "Lập trình mạng",
        "Học lập trình mạng giúp chúng ta hiểu rõ cách dữ liệu truyền qua giao thức TCP và UDP.",
    ),
    (
        str(uuid5(NAMESPACE_DNS, "ltm15.viettype.text.3.v1")),
        Difficulty.EASY,
        "Luyện gõ tiếng Việt",
        "Gõ phím tiếng Việt đều đặn mỗi ngày giúp tăng tốc độ và độ chính xác khi làm việc.",
    ),
    (
        str(uuid5(NAMESPACE_DNS, "ltm15.viettype.text.4.v1")),
        Difficulty.MEDIUM,
        "Đồng bộ mạng cục bộ",
        "Trong một mạng cục bộ, nhiều máy trạm có thể kết nối đồng thời tới máy chủ để trao đổi dữ liệu theo thời gian thực. Việc xử lý đồng bộ giúp mọi người chơi nhận được trạng thái nhất quán.",
    ),
    (
        str(uuid5(NAMESPACE_DNS, "ltm15.viettype.text.5.v1")),
        Difficulty.MEDIUM,
        "Thanh điệu tiếng Việt",
        "Tiếng Việt có hệ thống thanh điệu phong phú gồm sáu thanh khác nhau. Khi luyện tập gõ phím, người chơi cần chú ý phân biệt chính xác chữ hoa, chữ thường, dấu câu và từng dấu thanh trên mỗi từ.",
    ),
    (
        str(uuid5(NAMESPACE_DNS, "ltm15.viettype.text.6.v1")),
        Difficulty.MEDIUM,
        "Hàng đợi và luồng",
        "Ứng dụng mạng nhiều người chơi tách riêng luồng nhận dữ liệu, luồng gửi dữ liệu và luồng giao diện chính. Cách tổ chức này giúp màn hình luôn phản hồi mượt mà ngay cả khi mạng có độ trễ.",
    ),
    (
        str(uuid5(NAMESPACE_DNS, "ltm15.viettype.text.7.v1")),
        Difficulty.HARD,
        "Kiến trúc máy chủ",
        "Khi xây dựng ứng dụng đua gõ phím nhiều người chơi qua mạng LAN, máy chủ đóng vai trò nguồn sự thật duy nhất về thời gian xuất phát, tiến độ của từng thí sinh và thứ hạng về đích cuối cùng. Nhờ cơ chế đóng khung thông điệp và gom trạng thái theo chu kỳ hợp lý, hệ thống giữ được độ phản hồi mượt mà ngay cả khi nhiều người cùng thi đấu.",
    ),
    (
        str(uuid5(NAMESPACE_DNS, "ltm15.viettype.text.8.v1")),
        Difficulty.HARD,
        "Chuẩn hóa Unicode NFC",
        "Chuẩn hóa Unicode theo dạng NFC giúp các chuỗi ký tự tiếng Việt được biểu diễn thống nhất trước khi so sánh giữa máy khách và máy chủ. Dù người dùng sử dụng bộ gõ Telex hay VNI, hệ thống vẫn kiểm tra chính xác từng ký tự theo vị trí để tính tốc độ gõ và tỷ lệ chính xác một cách công bằng cho tất cả thí sinh.",
    ),
    (
        str(uuid5(NAMESPACE_DNS, "ltm15.viettype.text.9.v1")),
        Difficulty.HARD,
        "Kiểm soát lưu lượng",
        "Để tránh tình trạng một máy khách gửi quá nhiều gói tin cập nhật tiến độ làm nghẽn băng thông phòng đua, bộ giới hạn tần suất chỉ cho phép gửi khi số ký tự đúng thay đổi và không vượt quá năm lần mỗi giây. Máy chủ tiếp tục gom trạng thái toàn phòng theo chu kỳ hai trăm mili giây để cập nhật đường đua.",
    ),
)


def default_passages() -> tuple[TextPassage, ...]:
    """Build the built-in NFC-validated Vietnamese text passages."""
    return tuple(
        TextPassage(
            text_version_id=version_id,
            difficulty=difficulty,
            title=title,
            content=content,
            char_count=len(content),
        )
        for version_id, difficulty, title, content in _DEFAULT_RAW_PASSAGES
    )


class TextProvider:
    """In-memory text catalog selectable by difficulty."""

    def __init__(
        self,
        passages: Sequence[TextPassage] | None = None,
        *,
        rng: random.Random | None = None,
    ) -> None:
        source = default_passages() if passages is None else tuple(passages)
        self._by_difficulty: dict[Difficulty, tuple[TextPassage, ...]] = {
            level: tuple(item for item in source if item.difficulty is level)
            for level in Difficulty
        }
        self._rng = rng or random.Random()

    def select_random(self, difficulty: Difficulty) -> TextPassage | None:
        """Select one active passage matching difficulty, or None if unavailable."""
        candidates = self._by_difficulty.get(difficulty, ())
        if not candidates:
            return None
        return self._rng.choice(candidates)

    def select_for_practice(
        self,
        difficulty: Difficulty,
        *,
        preferred_version_ids: Collection[str] = frozenset(),
    ) -> TextPassage | None:
        """Select one practice passage, preferring played texts when racing a ghost."""
        candidates = self._by_difficulty.get(difficulty, ())
        if not candidates:
            return None
        if preferred_version_ids:
            preferred = tuple(item for item in candidates if item.text_version_id in preferred_version_ids)
            if preferred:
                return self._rng.choice(preferred)
        return self._rng.choice(candidates)

    def all_passages(self) -> tuple[TextPassage, ...]:
        return tuple(item for items in self._by_difficulty.values() for item in items)
