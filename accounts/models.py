from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.db import models
from django.core.validators import RegexValidator
from django.utils import timezone





validate_username_chars = RegexValidator(
    r"^[a-z0-9_]{3,20}$",
    "username فقط می‌تواند حروف کوچک لاتین، عدد و _ داشته باشد (۳ تا ۲۰ کاراکتر)",
)

class UserManager(BaseUserManager):

    use_in_migrations = True


    def _create_user(self, username, password, **extra):
        username = username.strip().lower()
        if not username:
            raise ValueError("username is empty!")
        user = self.model(username=username, **extra)
        user.set_password(password)
        user.save(using=self._db)

        return user


    def get_by_natural_key(self, username):
        # usernames are stored in lowercase, so "Ali" must also log in as "ali"
        return super().get_by_natural_key(username.strip().lower())


    def create_user(self, username, password=None, **extra):
        extra.setdefault('is_staff', False)
        extra.setdefault('is_superuser',False)
        return self._create_user(username, password, **extra)



    def create_superuser(self, username , password=None , **extra):
        extra.setdefault('is_staff', True)
        extra.setdefault('is_superuser', True)

        if extra.get("is_staff") is not True:
            raise ValueError("is_staff must be true")
        if extra.get("is_superuser") is not True:
            raise ValueError("is_superuser must be true")

        return self._create_user(username, password, **extra)





class User(AbstractBaseUser,PermissionsMixin):
    username = models.CharField("نام کاربری", max_length=20, unique=True, validators=[validate_username_chars ])
    is_staff = models.BooleanField("مدیر", default=False)
    is_active = models.BooleanField("فعال", default=True)
    date_joined = models.DateTimeField("تاریخ عضویت", auto_now_add=True)
    # the colour of this person's avatar and name, "#rrggbb" or empty (cosmetic, not secret)
    color = models.CharField("رنگ", max_length=7, blank=True, default="")

    USERNAME_FIELD = "username"
    REQUIRED_FIELDS=[]

    objects = UserManager()

    class Meta:
        verbose_name = "کاربر"
        verbose_name_plural = "کاربران"


class Invite(models.Model):
    # only the SHA-256 of the code is kept; the code itself is shown once
    code_hash = models.CharField("هش کد", max_length=64, unique=True)
    created_at = models.DateTimeField("ساخته‌شده در", auto_now_add=True)
    expires_at = models.DateTimeField("انقضا")
    used_at = models.DateTimeField("استفاده‌شده در", null=True, blank=True)
    used_by = models.OneToOneField(
        User,
        verbose_name="استفاده‌کننده",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="invite",
    )

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "دعوت‌نامه"
        verbose_name_plural = "دعوت‌نامه‌ها"

    def __str__(self):
        return f"Invite #{self.pk} ({self.status})"

    @property
    def status(self):
        if self.used_at:
            return "used"
        if self.expires_at <= timezone.now():
            return "expired"
        return "open"

    @classmethod
    def usable(cls):
        return cls.objects.filter(used_at__isnull=True, expires_at__gt=timezone.now())


class RateLimit(models.Model):
    """One fixed-window counter. See accounts/ratelimit.py."""
    # HMAC of scope + identifier: the table never holds an IP or username
    key = models.CharField(max_length=64, primary_key=True)
    window_start = models.DateTimeField()
    count = models.PositiveIntegerField(default=0)
