"""Dynamic multi-theme palette registry, live widget bindings, and ttk styling."""

from dataclasses import dataclass
import json
from pathlib import Path
import tkinter as tk
from tkinter import ttk
from weakref import WeakKeyDictionary


# Backward-compatible default (Light) constants for tests and callers.
BACKGROUND = "#F4F6FB"
SURFACE = "#FFFFFF"
SURFACE_ALT = "#F8FAFC"
BORDER = "#DCE3EC"
BORDER_STRONG = "#CBD5E1"
TEXT = "#0F172A"
MUTED = "#64748B"
BLUE = "#2563EB"
BLUE_HOVER = "#1D4ED8"
BLUE_LIGHT = "#DBEAFE"
BLUE_SOFT = "#EFF6FF"
HERO = "#EAF1FF"
SUCCESS = "#15803D"
SUCCESS_HOVER = "#166534"
SUCCESS_BG = "#DCFCE7"
WARNING = "#B45309"
WARNING_BG = "#FEF3C7"
ERROR = "#DC2626"
ERROR_BG = "#FEE2E2"
PURPLE = "#7C3AED"
GOLD = "#D97706"
GOLD_BG = "#FFFBEB"
SILVER = "#64748B"
SILVER_BG = "#F8FAFC"
BRONZE = "#B45309"
BRONZE_BG = "#FFF7ED"


@dataclass(frozen=True, slots=True)
class ThemePalette:
    """Complete semantic color palette for a VietType Race UI theme."""

    key: str
    label: str
    BACKGROUND: str
    SURFACE: str
    SURFACE_ALT: str
    BORDER: str
    BORDER_STRONG: str
    TEXT: str
    MUTED: str
    BLUE: str
    BLUE_HOVER: str
    BLUE_LIGHT: str
    BLUE_SOFT: str
    HERO: str
    HERO_BORDER: str
    HERO_TRACK_BG: str
    SUCCESS: str
    SUCCESS_HOVER: str
    SUCCESS_BG: str
    SUCCESS_BORDER: str
    WARNING: str
    WARNING_BG: str
    ERROR: str
    ERROR_BG: str
    ERROR_BORDER: str
    PURPLE: str
    PURPLE_BG: str
    GOLD: str
    GOLD_BG: str
    SILVER: str
    SILVER_BG: str
    BRONZE: str
    BRONZE_BG: str
    RACE_SELF_BG: str
    TAB_IDLE_BG: str
    CAR_GLOW: str


THEMES: dict[str, ThemePalette] = {
    "light": ThemePalette(
        key="light",
        label="☀  Sáng (Mặc định)",
        BACKGROUND="#F4F6FB",
        SURFACE="#FFFFFF",
        SURFACE_ALT="#F8FAFC",
        BORDER="#DCE3EC",
        BORDER_STRONG="#CBD5E1",
        TEXT="#0F172A",
        MUTED="#64748B",
        BLUE="#2563EB",
        BLUE_HOVER="#1D4ED8",
        BLUE_LIGHT="#DBEAFE",
        BLUE_SOFT="#EFF6FF",
        HERO="#EAF1FF",
        HERO_BORDER="#C7D8FA",
        HERO_TRACK_BG="#DCE7FA",
        SUCCESS="#15803D",
        SUCCESS_HOVER="#166534",
        SUCCESS_BG="#DCFCE7",
        SUCCESS_BORDER="#86EFAC",
        WARNING="#B45309",
        WARNING_BG="#FEF3C7",
        ERROR="#DC2626",
        ERROR_BG="#FEE2E2",
        ERROR_BORDER="#FCA5A5",
        PURPLE="#7C3AED",
        PURPLE_BG="#F3E8FF",
        GOLD="#D97706",
        GOLD_BG="#FFFBEB",
        SILVER="#64748B",
        SILVER_BG="#F8FAFC",
        BRONZE="#B45309",
        BRONZE_BG="#FFF7ED",
        RACE_SELF_BG="#F8FAFF",
        TAB_IDLE_BG="#E9EEF6",
        CAR_GLOW="#93C5FD",
    ),
    "dark": ThemePalette(
        key="dark",
        label="🌙  Tối (Dark Mode)",
        BACKGROUND="#0B1120",
        SURFACE="#161F33",
        SURFACE_ALT="#1E293B",
        BORDER="#2D3B55",
        BORDER_STRONG="#475569",
        TEXT="#F1F5F9",
        MUTED="#94A3B8",
        BLUE="#3B82F6",
        BLUE_HOVER="#2563EB",
        BLUE_LIGHT="#1E3A8A",
        BLUE_SOFT="#172554",
        HERO="#111C33",
        HERO_BORDER="#273B63",
        HERO_TRACK_BG="#1D2C4D",
        SUCCESS="#22C55E",
        SUCCESS_HOVER="#16A34A",
        SUCCESS_BG="#14532D",
        SUCCESS_BORDER="#166534",
        WARNING="#F59E0B",
        WARNING_BG="#451A03",
        ERROR="#F87171",
        ERROR_BG="#450A0A",
        ERROR_BORDER="#7F1D1D",
        PURPLE="#A78BFA",
        PURPLE_BG="#2E1065",
        GOLD="#FBBF24",
        GOLD_BG="#2C1D07",
        SILVER="#CBD5E1",
        SILVER_BG="#1E293B",
        BRONZE="#FB923C",
        BRONZE_BG="#2E1608",
        RACE_SELF_BG="#17233B",
        TAB_IDLE_BG="#111827",
        CAR_GLOW="#60A5FA",
    ),
    "ocean": ThemePalette(
        key="ocean",
        label="🌊  Xanh Đêm (Ocean)",
        BACKGROUND="#071526",
        SURFACE="#0E223B",
        SURFACE_ALT="#152E4F",
        BORDER="#21436E",
        BORDER_STRONG="#325D94",
        TEXT="#E6F1FF",
        MUTED="#8AA9CC",
        BLUE="#0EA5E9",
        BLUE_HOVER="#0284C7",
        BLUE_LIGHT="#075985",
        BLUE_SOFT="#0B3554",
        HERO="#0B1D36",
        HERO_BORDER="#1E4678",
        HERO_TRACK_BG="#133158",
        SUCCESS="#34D399",
        SUCCESS_HOVER="#10B981",
        SUCCESS_BG="#064E3B",
        SUCCESS_BORDER="#047857",
        WARNING="#FBBF24",
        WARNING_BG="#422006",
        ERROR="#FB7185",
        ERROR_BG="#4C0519",
        ERROR_BORDER="#881337",
        PURPLE="#818CF8",
        PURPLE_BG="#1E1B4B",
        GOLD="#FACC15",
        GOLD_BG="#282107",
        SILVER="#BAE6FD",
        SILVER_BG="#132A47",
        BRONZE="#FDBA74",
        BRONZE_BG="#2A190B",
        RACE_SELF_BG="#102B4A",
        TAB_IDLE_BG="#0A192F",
        CAR_GLOW="#38BDF8",
    ),
    "sunset": ThemePalette(
        key="sunset",
        label="🌆  Tím Neon (Violet)",
        BACKGROUND="#110E1B",
        SURFACE="#1C172C",
        SURFACE_ALT="#261F3B",
        BORDER="#3B3159",
        BORDER_STRONG="#52457A",
        TEXT="#F5F3FF",
        MUTED="#A99EC7",
        BLUE="#A855F7",
        BLUE_HOVER="#9333EA",
        BLUE_LIGHT="#4C1D95",
        BLUE_SOFT="#2E1065",
        HERO="#171228",
        HERO_BORDER="#433075",
        HERO_TRACK_BG="#241B40",
        SUCCESS="#34D399",
        SUCCESS_HOVER="#10B981",
        SUCCESS_BG="#064E3B",
        SUCCESS_BORDER="#059669",
        WARNING="#FBBF24",
        WARNING_BG="#451A03",
        ERROR="#F87171",
        ERROR_BG="#450A0A",
        ERROR_BORDER="#991B1B",
        PURPLE="#EC4899",
        PURPLE_BG="#500724",
        GOLD="#FDE047",
        GOLD_BG="#2D2508",
        SILVER="#DDD6FE",
        SILVER_BG="#241D38",
        BRONZE="#FDBA74",
        BRONZE_BG="#2E180A",
        RACE_SELF_BG="#241A3E",
        TAB_IDLE_BG="#151124",
        CAR_GLOW="#C084FC",
    ),
}

THEME_CHOICES: tuple[tuple[str, str], ...] = tuple(
    (key, palette.label) for key, palette in THEMES.items()
)
THEME_KEY_BY_LABEL: dict[str, str] = {palette.label: key for key, palette in THEMES.items()}

_PREFERENCE_PATH = Path("data/ui_theme.json")
_ACTIVE_THEME_KEY = "light"

# WeakKeyDictionaries keep zero strong references to widgets so .destroy() releases cleanly.
_WIDGET_BINDINGS: WeakKeyDictionary[tk.Misc, dict[str, str]] = WeakKeyDictionary()
_TREE_TAGS: WeakKeyDictionary[ttk.Treeview, list[tuple[str, dict[str, str]]]] = WeakKeyDictionary()
_TEXT_TAGS: WeakKeyDictionary[tk.Text, list[tuple[str, dict[str, str]]]] = WeakKeyDictionary()
_THEME_HOOKS: WeakKeyDictionary[tk.Misc, str] = WeakKeyDictionary()


def get_active_theme_key() -> str:
    """Return the active theme key ('light', 'dark', 'ocean', or 'sunset')."""
    return _ACTIVE_THEME_KEY


def get_palette(theme_key: str | None = None) -> ThemePalette:
    """Return the ThemePalette for the requested or currently active theme."""
    key = theme_key or _ACTIVE_THEME_KEY
    return THEMES.get(key, THEMES["light"])


_LEGACY_HEX_TO_TOKEN: dict[str, str] = {
    MUTED: "MUTED",
    TEXT: "TEXT",
    BLUE: "BLUE",
    SUCCESS: "SUCCESS",
    WARNING: "WARNING",
    ERROR: "ERROR",
    PURPLE: "PURPLE",
    GOLD: "GOLD",
    BACKGROUND: "BACKGROUND",
    SURFACE: "SURFACE",
}


def resolve_theme_color(color_or_token: str) -> str:
    """Resolve a legacy hex constant or semantic token name using the active palette."""
    palette = get_palette()
    token = _LEGACY_HEX_TO_TOKEN.get(color_or_token, color_or_token)
    if hasattr(palette, token):
        return str(getattr(palette, token))
    return color_or_token


def set_active_theme(theme_key: str) -> ThemePalette:
    """Set the active in-memory theme and return its palette."""
    global _ACTIVE_THEME_KEY
    if theme_key not in THEMES:
        raise ValueError(f"Unknown theme key: {theme_key}")
    _ACTIVE_THEME_KEY = theme_key
    return THEMES[theme_key]


def load_theme_preference(path: Path | None = None) -> str:
    """Load saved theme preference from disk, defaulting cleanly to 'light'."""
    target = path or _PREFERENCE_PATH
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "light"
    key = raw.get("theme") if isinstance(raw, dict) else None
    return key if isinstance(key, str) and key in THEMES else "light"


def save_theme_preference(theme_key: str, path: Path | None = None) -> None:
    """Persist the user's chosen theme key locally (non-fatal on I/O errors)."""
    if theme_key not in THEMES:
        return
    target = path or _PREFERENCE_PATH
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({"theme": theme_key}, indent=2), encoding="utf-8")
    except OSError:
        pass


def theme_widget(widget: tk.Misc, **option_tokens: str) -> tk.Misc:
    """Bind semantic color tokens to a tk widget and apply the active palette now."""
    _WIDGET_BINDINGS[widget] = dict(option_tokens)
    palette = get_palette()
    widget.configure(**{opt: getattr(palette, tok) for opt, tok in option_tokens.items()})
    return widget


def theme_tree_tag(tree: ttk.Treeview, tag: str, **option_tokens: str) -> None:
    """Bind semantic color tokens to a Treeview tag and apply immediately."""
    entries = _TREE_TAGS.setdefault(tree, [])
    entries = [(existing_tag, opts) for existing_tag, opts in entries if existing_tag != tag]
    entries.append((tag, dict(option_tokens)))
    _TREE_TAGS[tree] = entries
    palette = get_palette()
    tree.tag_configure(tag, **{opt: getattr(palette, tok) for opt, tok in option_tokens.items()})


def theme_text_tag(text_widget: tk.Text, tag: str, **option_tokens: str) -> None:
    """Bind semantic color tokens to a Text tag and apply immediately."""
    entries = _TEXT_TAGS.setdefault(text_widget, [])
    entries = [(existing_tag, opts) for existing_tag, opts in entries if existing_tag != tag]
    entries.append((tag, dict(option_tokens)))
    _TEXT_TAGS[text_widget] = entries
    palette = get_palette()
    text_widget.tag_configure(
        tag, **{opt: getattr(palette, tok) for opt, tok in option_tokens.items()},
    )


def theme_hook(widget: tk.Misc, method_name: str) -> None:
    """Register a method name on widget to invoke on live theme updates (no strong ref cycle)."""
    _THEME_HOOKS[widget] = method_name


def configure_ttk_styles(
    root: tk.Misc,
    font_family: str = "Segoe UI",
    palette: ThemePalette | None = None,
) -> None:
    """Apply consistent, theme-aware clam ttk styling across all client views."""
    p = palette or get_palette()
    style = ttk.Style(root)
    style.theme_use("clam")

    # Combobox popdown colors
    try:
        root.option_add("*TCombobox*Listbox.background", p.SURFACE)
        root.option_add("*TCombobox*Listbox.foreground", p.TEXT)
        root.option_add("*TCombobox*Listbox.selectBackground", p.BLUE_LIGHT)
        root.option_add("*TCombobox*Listbox.selectForeground", p.TEXT)
    except tk.TclError:
        pass

    style.configure("TFrame", background=p.SURFACE)
    style.configure("TLabel", background=p.SURFACE, foreground=p.TEXT, font=(font_family, 10))

    # Primary CTA button
    style.configure(
        "Connect.TButton",
        background=p.BLUE,
        foreground="#FFFFFF",
        font=(font_family, 10, "bold"),
        padding=(16, 8),
        borderwidth=1,
        relief="flat",
        bordercolor=p.BLUE,
        focuscolor=p.BLUE_LIGHT,
    )
    style.map(
        "Connect.TButton",
        background=[("disabled", p.BORDER), ("pressed", p.BLUE_HOVER), ("active", p.BLUE_HOVER)],
        bordercolor=[("disabled", p.BORDER), ("active", p.BLUE_HOVER)],
        foreground=[("disabled", p.MUTED)],
    )

    # Success action button
    style.configure(
        "Success.TButton",
        background=p.SUCCESS,
        foreground="#FFFFFF",
        font=(font_family, 10, "bold"),
        padding=(16, 8),
        borderwidth=1,
        relief="flat",
        bordercolor=p.SUCCESS,
        focuscolor=p.SUCCESS_BG,
    )
    style.map(
        "Success.TButton",
        background=[
            ("disabled", p.BORDER),
            ("pressed", p.SUCCESS_HOVER),
            ("active", p.SUCCESS_HOVER),
        ],
        bordercolor=[("disabled", p.BORDER), ("active", p.SUCCESS_HOVER)],
        foreground=[("disabled", p.MUTED)],
    )

    # Secondary neutral outline button
    style.configure(
        "Secondary.TButton",
        background=p.SURFACE,
        foreground=p.TEXT,
        font=(font_family, 10, "bold"),
        padding=(12, 7),
        borderwidth=1,
        relief="flat",
        bordercolor=p.BORDER_STRONG,
        lightcolor=p.SURFACE,
        darkcolor=p.SURFACE,
        focuscolor=p.BLUE_LIGHT,
    )
    style.map(
        "Secondary.TButton",
        background=[("disabled", p.SURFACE_ALT), ("pressed", p.BLUE_LIGHT), ("active", p.BLUE_SOFT)],
        bordercolor=[("disabled", p.BORDER), ("active", p.BLUE)],
        foreground=[("disabled", p.MUTED), ("active", p.BLUE)],
    )

    # Subtle danger outline button
    style.configure(
        "Danger.TButton",
        background=p.SURFACE,
        foreground=p.ERROR,
        font=(font_family, 10, "bold"),
        padding=(12, 7),
        borderwidth=1,
        relief="flat",
        bordercolor=p.ERROR_BORDER,
        lightcolor=p.SURFACE,
        darkcolor=p.SURFACE,
        focuscolor=p.ERROR_BG,
    )
    style.map(
        "Danger.TButton",
        background=[("disabled", p.SURFACE_ALT), ("pressed", p.ERROR_BG), ("active", p.ERROR_BG)],
        bordercolor=[("disabled", p.BORDER), ("active", p.ERROR)],
        foreground=[("disabled", p.MUTED), ("active", p.ERROR)],
    )

    # Clean text entries & comboboxes
    style.configure(
        "Endpoint.TEntry",
        fieldbackground=p.SURFACE,
        foreground=p.TEXT,
        bordercolor=p.BORDER_STRONG,
        lightcolor=p.SURFACE,
        darkcolor=p.SURFACE,
        padding=(10, 7),
        insertcolor=p.TEXT,
    )
    style.map(
        "Endpoint.TEntry",
        bordercolor=[("focus", p.BLUE), ("hover", p.BLUE)],
        fieldbackground=[("disabled", p.SURFACE_ALT)],
        foreground=[("disabled", p.MUTED)],
    )

    style.configure(
        "TCombobox",
        fieldbackground=p.SURFACE,
        background=p.SURFACE_ALT,
        foreground=p.TEXT,
        bordercolor=p.BORDER_STRONG,
        arrowcolor=p.MUTED,
        lightcolor=p.SURFACE,
        darkcolor=p.SURFACE,
        padding=(8, 6),
        selectbackground=p.BLUE_LIGHT,
        selectforeground=p.TEXT,
    )
    style.map(
        "TCombobox",
        bordercolor=[("focus", p.BLUE), ("hover", p.BLUE)],
        fieldbackground=[("readonly", p.SURFACE), ("disabled", p.SURFACE_ALT)],
        foreground=[("readonly", p.TEXT), ("disabled", p.MUTED)],
    )

    style.configure(
        "TCheckbutton",
        background=p.BACKGROUND,
        foreground=p.TEXT,
        font=(font_family, 9, "bold"),
        focuscolor=p.BLUE_LIGHT,
    )
    style.map(
        "TCheckbutton",
        background=[("active", p.BACKGROUND), ("disabled", p.BACKGROUND)],
        foreground=[("disabled", p.MUTED)],
    )

    # Tables (Treeview)
    style.configure(
        "Servers.Treeview",
        background=p.SURFACE,
        fieldbackground=p.SURFACE,
        foreground=p.TEXT,
        bordercolor=p.BORDER,
        lightcolor=p.BORDER,
        darkcolor=p.BORDER,
        rowheight=32,
        font=(font_family, 10),
    )
    style.configure(
        "Servers.Treeview.Heading",
        background=p.SURFACE_ALT,
        foreground=p.MUTED,
        font=(font_family, 9, "bold"),
        padding=(10, 7),
        relief="flat",
        borderwidth=1,
        bordercolor=p.BORDER,
        darkcolor=p.BORDER,
        lightcolor=p.SURFACE_ALT,
    )
    style.map(
        "Servers.Treeview",
        background=[("selected", p.BLUE_LIGHT)],
        foreground=[("selected", p.TEXT)],
    )
    style.map(
        "Servers.Treeview.Heading",
        background=[("active", p.HERO)],
        foreground=[("active", p.BLUE)],
    )

    # Notebook tabs
    style.configure(
        "TNotebook",
        background=p.BACKGROUND,
        borderwidth=0,
        tabmargins=(0, 0, 0, 0),
    )
    style.configure(
        "TNotebook.Tab",
        background=p.TAB_IDLE_BG,
        foreground=p.MUTED,
        font=(font_family, 10, "bold"),
        padding=(18, 9),
        borderwidth=0,
        focuscolor=p.SURFACE,
    )
    style.map(
        "TNotebook.Tab",
        background=[("selected", p.SURFACE), ("active", p.BLUE_SOFT)],
        foreground=[("selected", p.BLUE), ("active", p.TEXT)],
        padding=[("selected", (18, 10))],
    )

    # Modern slim scrollbar
    style.configure(
        "Vertical.TScrollbar",
        background=p.BORDER_STRONG,
        troughcolor=p.SURFACE_ALT,
        bordercolor=p.SURFACE_ALT,
        lightcolor=p.BORDER_STRONG,
        darkcolor=p.BORDER_STRONG,
        arrowcolor=p.MUTED,
        relief="flat",
        width=10,
    )
    style.map(
        "Vertical.TScrollbar",
        background=[("active", p.MUTED), ("pressed", p.BLUE)],
    )


def apply_theme(root: tk.Misc, theme_key: str, font_family: str = "Segoe UI") -> ThemePalette:
    """Switch active theme and repaint ttk styles plus all live bound widgets/hooks."""
    palette = set_active_theme(theme_key)
    configure_ttk_styles(root, font_family, palette)
    if root.winfo_exists():
        try:
            root.configure(bg=palette.BACKGROUND)
        except tk.TclError:
            pass

    for widget, tokens in list(_WIDGET_BINDINGS.items()):
        if not widget.winfo_exists():
            continue
        try:
            widget.configure(**{opt: getattr(palette, tok) for opt, tok in tokens.items()})
        except tk.TclError:
            pass

    for tree, entries in list(_TREE_TAGS.items()):
        if not tree.winfo_exists():
            continue
        for tag, tokens in entries:
            try:
                tree.tag_configure(tag, **{opt: getattr(palette, tok) for opt, tok in tokens.items()})
            except tk.TclError:
                pass

    for text_w, entries in list(_TEXT_TAGS.items()):
        if not text_w.winfo_exists():
            continue
        for tag, tokens in entries:
            try:
                text_w.tag_configure(tag, **{opt: getattr(palette, tok) for opt, tok in tokens.items()})
            except tk.TclError:
                pass

    for owner, method_name in list(_THEME_HOOKS.items()):
        if not owner.winfo_exists():
            continue
        callback = getattr(owner, method_name, None)
        if callable(callback):
            callback()

    return palette


def configure_zebra_tags(tree: ttk.Treeview) -> None:
    """Register theme-reactive alternating row tags on a Treeview."""
    theme_tree_tag(tree, "odd", background="SURFACE")
    theme_tree_tag(tree, "even", background="SURFACE_ALT")


def release_widget_refs(widget: tk.Misc) -> None:
    """Unregister theme bindings and break Variable/child reference cycles after widget destruction."""
    _WIDGET_BINDINGS.pop(widget, None)
    _TREE_TAGS.pop(widget, None)
    _TEXT_TAGS.pop(widget, None)
    _THEME_HOOKS.pop(widget, None)
    for key, value in list(vars(widget).items()):
        if key != "master" and isinstance(value, (tk.Variable, tk.Misc)):
            delattr(widget, key)
