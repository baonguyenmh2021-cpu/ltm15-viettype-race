"""Create a room and display its current members."""

import tkinter as tk
from tkinter import simpledialog, ttk

from common.constants import MAX_ROOM_PLAYERS, MIN_ROOM_PLAYERS
from common.enums import Difficulty, RoomType
from common.models import RoomSnapshot
from common.validators import PASSWORD, ROOM_NAME
from client.ui.theme import BORDER, ERROR, MUTED, SURFACE, TEXT


class CreateRoomDialog(simpledialog.Dialog):
    def body(self, master: tk.Frame) -> ttk.Entry:
        self._room_name = tk.StringVar(self)
        self._capacity = tk.StringVar(self, value="4")
        self._type = tk.StringVar(self, value="Công khai")
        self._difficulty = tk.StringVar(self, value="Dễ")
        self._password = tk.StringVar(self)
        self._error = tk.StringVar(self)
        name_entry = ttk.Entry(master, textvariable=self._room_name, width=31)
        room_type = ttk.Combobox(master, textvariable=self._type, state="readonly",
                                 values=("Công khai", "Riêng tư"))
        self._password_entry = ttk.Entry(master, textvariable=self._password, show="●", state="disabled")
        room_type.bind("<<ComboboxSelected>>", self._update_password)
        rows = (
            ("Tên phòng", name_entry),
            ("Sức chứa", ttk.Combobox(master, state="readonly", textvariable=self._capacity,
                                     values=tuple(range(MIN_ROOM_PLAYERS, MAX_ROOM_PLAYERS + 1)))),
            ("Loại phòng", room_type),
            ("Độ khó", ttk.Combobox(master, state="readonly", textvariable=self._difficulty,
                                   values=("Dễ", "Vừa", "Khó"))),
            ("Mật khẩu phòng", self._password_entry),
        )
        for row, (label, widget) in enumerate(rows):
            ttk.Label(master, text=label).grid(row=row, column=0, sticky="w", padx=8, pady=4)
            widget.grid(row=row, column=1, sticky="ew", padx=8, pady=4)
        ttk.Label(master, textvariable=self._error, foreground=ERROR, wraplength=310).grid(
            row=len(rows), column=0, columnspan=2, sticky="w", padx=8, pady=4,
        )
        return name_entry

    def _update_password(self, _event: tk.Event) -> None:
        private = self._type.get() == "Riêng tư"
        self._password_entry.configure(state="normal" if private else "disabled")
        if not private:
            self._password.set("")

    def buttonbox(self) -> None:
        row = ttk.Frame(self)
        ttk.Button(row, text="Tạo phòng", command=self.ok, style="Connect.TButton").pack(side="left", padx=4)
        ttk.Button(row, text="Hủy", command=self.cancel, style="Secondary.TButton").pack(side="left", padx=4)
        row.pack(pady=(0, 12))
        self.bind("<Return>", self.ok)
        self.bind("<Escape>", self.cancel)

    def validate(self) -> bool:
        if not ROOM_NAME.check(self._room_name.get().strip()):
            self._error.set("Nhập tên phòng từ 1 đến 50 ký tự.")
            return False
        if self._type.get() == "Riêng tư" and not PASSWORD.check(self._password.get()):
            self._error.set("Nhập mật khẩu phòng từ 1 đến 128 ký tự.")
            return False
        return True

    def apply(self) -> None:
        private = self._type.get() == "Riêng tư"
        self.result = {
            "name": self._room_name.get().strip(), "capacity": int(self._capacity.get()),
            "room_type": RoomType.PRIVATE if private else RoomType.PUBLIC,
            "difficulty": {"Dễ": Difficulty.EASY, "Vừa": Difficulty.MEDIUM, "Khó": Difficulty.HARD}[
                self._difficulty.get()
            ],
            "password": self._password.get() if private else None,
        }
        self._password.set("")


class RoomView(tk.Frame):
    def __init__(self, parent: tk.Tk, snapshot: RoomSnapshot, *, identity_id: str,
                 font_family: str, on_leave) -> None:
        super().__init__(parent, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1)
        self.room_id = snapshot.room_id
        self._identity_id = identity_id
        self.title = tk.StringVar(self)
        self.occupancy = tk.StringVar(self)
        self.message = tk.StringVar(self)
        content = tk.Frame(self, bg=SURFACE)
        content.pack(fill="both", expand=True, padx=24, pady=20)
        header = tk.Frame(content, bg=SURFACE)
        header.pack(fill="x")
        tk.Label(header, textvariable=self.title, bg=SURFACE, fg=TEXT,
                 font=(font_family, 22, "bold"), anchor="w").pack(side="left", fill="x", expand=True)
        self.leave_button = ttk.Button(header, text="Rời phòng", command=on_leave, style="Secondary.TButton")
        self.leave_button.pack(side="right")
        tk.Label(content, textvariable=self.occupancy, bg=SURFACE, fg=MUTED,
                 font=(font_family, 10), anchor="w").pack(fill="x", pady=(5, 14))
        self.members = ttk.Treeview(content, columns=("name", "role"), show="headings",
                                    style="Servers.Treeview", selectmode="none")
        self.members.heading("name", text="Người chơi", anchor="w")
        self.members.heading("role", text="Vai trò", anchor="w")
        self.members.column("role", width=150, stretch=False)
        self.members.pack(fill="both", expand=True)
        tk.Label(content, textvariable=self.message, bg=SURFACE, fg=ERROR,
                 font=(font_family, 10), anchor="w").pack(fill="x", pady=(8, 0))
        self.display(snapshot)

    def display(self, snapshot: RoomSnapshot) -> None:
        self.title.set(snapshot.room_name)
        difficulty = {Difficulty.EASY: "Dễ", Difficulty.MEDIUM: "Vừa", Difficulty.HARD: "Khó"}
        self.occupancy.set(f"{len(snapshot.members)}/{snapshot.capacity} người · {difficulty[snapshot.difficulty]}")
        self.members.delete(*self.members.get_children())
        for member in snapshot.members:
            name = f"{member.name} (Bạn)" if member.id == self._identity_id else member.name
            role = "Chủ phòng" if member.id == snapshot.host_id else "Thành viên"
            self.members.insert("", "end", values=(name, role))

    def set_busy(self, busy: bool) -> None:
        self.leave_button.configure(state="disabled" if busy else "normal")
