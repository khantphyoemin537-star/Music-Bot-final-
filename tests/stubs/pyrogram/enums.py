import enum


class ParseMode(enum.Enum):
    HTML = "html"
    MARKDOWN = "markdown"


class ChatType(enum.Enum):
    PRIVATE = "private"
    GROUP = "group"
    SUPERGROUP = "supergroup"
    CHANNEL = "channel"


class ChatMemberStatus(enum.Enum):
    OWNER = "owner"
    ADMINISTRATOR = "administrator"
    MEMBER = "member"
    LEFT = "left"
    BANNED = "banned"
