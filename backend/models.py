from datetime import datetime

from sqlalchemy import Index, func, Column, Integer, String, Text, DateTime, ForeignKey, JSON, Boolean, Float, Date
from sqlalchemy.orm import relationship

from database import Base
from timeutil import utcnow


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    public_id = Column(String, unique=True, nullable=True, index=True)
    username = Column(String, unique=True, index=True, nullable=False)
    email = Column(String, unique=True, index=True, nullable=False)
    hashed_password = Column(String, nullable=False)
    name = Column(String, nullable=True)
    phone = Column(String, unique=True, nullable=True, index=True)
    token_version = Column(Integer, nullable=False, default=0, server_default="0")
    # کاربرانی که با تلگرام ساخته می‌شوند رمز واقعی ندارند؛ این پرچم اجازهٔ تعیین اولین رمز را می‌دهد.
    password_set = Column(Boolean, nullable=False, default=True, server_default="true")
    created_at = Column(DateTime, default=utcnow)

    bookmarks = relationship("Bookmark", back_populates="user", cascade="all, delete-orphan")
    notes = relationship("Note", back_populates="user", cascade="all, delete-orphan")
    ghazal_views = relationship("GhazalView", back_populates="user")


class OTPCode(Base):
    __tablename__ = "otp_codes"
    id = Column(Integer, primary_key=True, index=True)
    phone = Column(String, nullable=False, index=True)
    code = Column(String, nullable=False)
    purpose = Column(String, nullable=False)
    created_at = Column(DateTime, default=utcnow)
    expires_at = Column(DateTime, nullable=False)
    used = Column(Boolean, default=False)
    attempts = Column(Integer, default=0)


class Bookmark(Base):
    __tablename__ = "bookmarks"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    poem_type = Column(String, nullable=False)
    poem_id = Column(Integer, nullable=False)
    couplet_index = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=utcnow)

    user = relationship("User", back_populates="bookmarks")

    __table_args__ = (
        Index("uq_bookmarks_user_poem", "user_id", "poem_type", "poem_id",
              func.coalesce(couplet_index, -1), unique=True),
    )


class Note(Base):
    __tablename__ = "notes"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    poem_type = Column(String, nullable=False)
    poem_id = Column(Integer, nullable=False)
    couplet_index = Column(Integer, nullable=True)
    text = Column(Text, nullable=False)
    created_at = Column(DateTime, default=utcnow)

    user = relationship("User", back_populates="notes")

    __table_args__ = (
        Index("uq_notes_user_poem", "user_id", "poem_type", "poem_id",
              func.coalesce(couplet_index, -1), unique=True),
    )


class KeywordCooccurrence(Base):
    __tablename__ = "keyword_cooccurrence"

    id = Column(Integer, primary_key=True, index=True)
    keyword_a_id = Column(Integer, ForeignKey("keywords.id"), index=True)
    keyword_b_id = Column(Integer, ForeignKey("keywords.id"), index=True)
    co_count = Column(Integer, default=0)      # تعداد بیت‌های مشترک
    score = Column(Float, default=0.0)         # PPMI با تخفیف

    keyword_a = relationship("Keyword", foreign_keys=[keyword_a_id])
    keyword_b = relationship("Keyword", foreign_keys=[keyword_b_id])


class Ghazal(Base):
    __tablename__ = "ghazals"

    id = Column(Integer, primary_key=True, index=True)
    number = Column(Integer, unique=True, nullable=False, index=True)
    title = Column(String, nullable=True)
    couplets = Column(JSON, nullable=False)
    vazn = Column(String, nullable=True)

    keywords = relationship("GhazalKeyword", back_populates="ghazal", cascade="all, delete-orphan")
    views = relationship("GhazalView", back_populates="ghazal")


class Keyword(Base):
    __tablename__ = "keywords"

    id = Column(Integer, primary_key=True, index=True)
    word = Column(String, unique=True, nullable=False, index=True)
    count = Column(Integer, nullable=True)
    percentage = Column(String, nullable=True)
    meaning = Column(Text, nullable=True)
    category = Column(String, nullable=True)
    maqam = Column(String, nullable=True)
    contrast = Column(String, nullable=True)

    ghazals = relationship("GhazalKeyword", back_populates="keyword", cascade="all, delete-orphan")
    terjees = relationship("TerjeeKeyword", back_populates="keyword", cascade="all, delete-orphan")


class GhazalKeyword(Base):
    __tablename__ = "ghazal_keywords"

    id = Column(Integer, primary_key=True, index=True)
    ghazal_id = Column(Integer, ForeignKey("ghazals.id"), nullable=False)
    keyword_id = Column(Integer, ForeignKey("keywords.id"), nullable=False)
    count = Column(Integer, nullable=False, default=1)

    ghazal = relationship("Ghazal", back_populates="keywords")
    keyword = relationship("Keyword", back_populates="ghazals")


class Terjee(Base):
    __tablename__ = "terjees"

    id = Column(Integer, primary_key=True, index=True)
    number = Column(Integer, unique=True, nullable=False, index=True)
    couplets = Column(JSON, nullable=False)

    keywords = relationship("TerjeeKeyword", back_populates="terjee", cascade="all, delete-orphan")


class TerjeeKeyword(Base):
    __tablename__ = "terjee_keywords"

    id = Column(Integer, primary_key=True, index=True)
    terjee_id = Column(Integer, ForeignKey("terjees.id"), nullable=False)
    keyword_id = Column(Integer, ForeignKey("keywords.id"), nullable=False)
    count = Column(Integer, nullable=False, default=1)

    terjee = relationship("Terjee", back_populates="keywords")
    keyword = relationship("Keyword", back_populates="terjees")


class GhazalView(Base):
    __tablename__ = "ghazal_views"

    user_id = Column(Integer, ForeignKey("users.id"), primary_key=True)
    ghazal_id = Column(Integer, ForeignKey("ghazals.id"), primary_key=True)
    view_count = Column(Integer, default=1)
    last_viewed_at = Column(DateTime, default=utcnow)
    finished_at = Column(DateTime, nullable=True)   # نخستین باری که تا بیت آخر خوانده شد

    user = relationship("User", back_populates="ghazal_views")
    ghazal = relationship("Ghazal", back_populates="views")


class Zand(Base):
    __tablename__ = "zand"

    id = Column(Integer, primary_key=True, index=True)
    number = Column(Integer, unique=True, nullable=False, index=True)
    title = Column(String, nullable=False)
    type = Column(String, nullable=False)
    content = Column(Text, nullable=True)


class ChaharOnsor(Base):
    __tablename__ = "chahar_onsor"

    id = Column(Integer, primary_key=True, index=True)
    number = Column(Integer, unique=True, nullable=False, index=True)
    title = Column(String, nullable=False)
    part = Column(String, nullable=True)
    type = Column(String, nullable=False)
    content = Column(Text, nullable=True)


class MohitAzam(Base):
    __tablename__ = "mohit_azam"

    id = Column(Integer, primary_key=True, index=True)
    number = Column(Integer, unique=True, nullable=False, index=True)
    title = Column(String, nullable=False)
    part = Column(String, nullable=True)
    type = Column(String, nullable=False)      # preface | opening | topic | story
    couplets = Column(JSON, nullable=True)
    content = Column(Text, nullable=True)      # فقط دیباچه (نثر آمیخته به نظم)
    note = Column(Text, nullable=True)


class Khanesh(Base):
    __tablename__ = "khanesh"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String, nullable=False)
    slug = Column(String, unique=True, nullable=False, index=True)
    content = Column(Text, nullable=False)
    terjee_number = Column(Integer, ForeignKey("terjees.number"), nullable=False)
    instructor = Column(String, nullable=False)
    role = Column(String, nullable=True)
    tags = Column(JSON, default=list)
    published_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow)


class Pajvak(Base):
    __tablename__ = "pajvaks"

    id = Column(Integer, primary_key=True, index=True)
    slug = Column(String, unique=True, nullable=False, index=True)
    title = Column(String, nullable=False)
    ref_type = Column(String, nullable=False)  # beit | ghazal | band
    ref_ghazal_number = Column(Integer, nullable=True, index=True)
    ref_beit_index = Column(Integer, nullable=True)
    ref_terjee_number = Column(Integer, nullable=True, index=True)
    cover_filename = Column(String, nullable=True)
    audio_filename = Column(String, nullable=True)
    audio_duration = Column(Integer, nullable=True)
    video_url = Column(String, nullable=True)
    poem = Column(JSON, nullable=True)
    narrative = Column(JSON, nullable=True)
    credits = Column(JSON, nullable=True)
    published_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow)


class UserActivity(Base):
    __tablename__ = "user_activity"

    user_id = Column(Integer, ForeignKey("users.id"), primary_key=True)
    date = Column(Date, primary_key=True, index=True)
    created_at = Column(DateTime, default=utcnow)

    user = relationship("User")


class GhazalAudio(Base):
    """زمان‌بندی روخوانی هر غزل (فایل صوتی جدا از دیتابیس سرو می‌شود)."""
    __tablename__ = "ghazal_audio"

    id = Column(Integer, primary_key=True, index=True)
    ghazal_number = Column(Integer, ForeignKey("ghazals.number"), unique=True, nullable=False, index=True)
    duration = Column(Float, nullable=False)
    beyts = Column(JSON, nullable=False)
    created_at = Column(DateTime, default=utcnow)


class GhazalVisit(Base):
    """هر بازدید غزل به‌صورت یک رویداد جدا برای صفحهٔ تاریخچه."""
    __tablename__ = "ghazal_visits"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    ghazal_id = Column(Integer, ForeignKey("ghazals.id"), nullable=False, index=True)
    visited_at = Column(DateTime, default=utcnow, index=True)


class ContactMessage(Base):
    __tablename__ = "contact_messages"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    name = Column(String, nullable=True)
    contact = Column(String, nullable=True)
    subject = Column(String, nullable=False)
    message = Column(Text, nullable=False)
    poem_type = Column(String, nullable=True)
    poem_id = Column(Integer, nullable=True)
    couplet_index = Column(Integer, nullable=True)
    status = Column(String, nullable=False, default="new", server_default="new")
    created_at = Column(DateTime, default=utcnow, index=True)


class TelegramLoginRequest(Base):
    """درخواست ورود/ثبت‌نام با OIDC تلگرام (state/verifier/nonce)."""
    __tablename__ = "telegram_login_requests"

    id = Column(Integer, primary_key=True, index=True)
    state = Column(String, unique=True, nullable=False, index=True)
    verifier = Column(String, nullable=False)
    nonce = Column(String, nullable=False)
    purpose = Column(String, nullable=False)  # login | signup
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    ip = Column(String, nullable=True)
    user_agent = Column(String, nullable=True)
    created_at = Column(DateTime, default=utcnow)
    expires_at = Column(DateTime, nullable=False)
    consumed_at = Column(DateTime, nullable=True)


class TelegramLoginCode(Base):
    """کد یک‌بارمصرف برای تحویل توکنِ نشست به SPA پس از بازگشت از تلگرام."""
    __tablename__ = "telegram_login_codes"

    code = Column(String, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime, default=utcnow)
    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)


class TelegramAccount(Base):
    """اتصال حساب تلگرام به کاربر. شمارهٔ تأییدشدهٔ تلگرام هویت اصلی است."""
    __tablename__ = "telegram_accounts"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), unique=True, nullable=False, index=True)
    telegram_id = Column(String, unique=True, nullable=False, index=True)
    sub = Column(String, nullable=True)
    username = Column(String, nullable=True)
    phone = Column(String, nullable=True)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow)
