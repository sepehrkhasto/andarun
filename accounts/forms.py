from django import forms
from django.conf import settings
from django.contrib.auth.forms import AdminUserCreationForm, UserChangeForm, UserCreationForm
from django.db import transaction
from django.forms.utils import ErrorDict
from django.utils import timezone

from .invites import hash_code
from .models import Invite, User


INVALID_INVITE = "کد دعوت معتبر نیست."


class CustomAdminUserCreationForm(AdminUserCreationForm):
    class Meta(AdminUserCreationForm.Meta):
        model = User
        fields = ("username",)


class CustomUserChangeForm(UserChangeForm):
    class Meta(UserChangeForm.Meta):
        model = User


class SignupForm(UserCreationForm):
    invite_code = forms.CharField(
        label="کد دعوت",
        max_length=40,
        widget=forms.TextInput(attrs={"autocomplete": "off", "dir": "ltr"}),
    )
    pseudonym = forms.BooleanField(
        label="تأیید می‌کنم این نام کاربری اسم واقعی من نیست و یه نام مستعاره.",
        error_messages={"required": "نام کاربری باید مستعار باشه؛ این گزینه رو تأیید کن."},
    )

    field_order = ["invite_code", "username", "password1", "password2", "pseudonym"]

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("invite_code", "username")
        labels = {"username": "نام کاربری (مستعار)"}
        help_texts = {
            "username": "اسم واقعی، فامیلی یا چیزی که تو رو لو بده ننویس. "
                        "فقط حروف کوچک انگلیسی، عدد و _ (۳ تا ۲۰ کاراکتر).",
        }

    def clean_invite_code(self):
        code_hash = hash_code(self.cleaned_data["invite_code"])
        invite = Invite.usable().filter(code_hash=code_hash).first()
        if invite is None:
            # one message for wrong, used and expired codes: no hints
            raise forms.ValidationError(INVALID_INVITE)
        self.invite = invite
        return code_hash

    def clean_username(self):
        # the model only accepts lowercase, so "Ali" becomes "ali" here
        self.cleaned_data["username"] = self.cleaned_data["username"].strip().lower()
        return super().clean_username()

    def full_clean(self):
        super().full_clean()
        # Without a valid invite, show only the invite error. Otherwise a
        # stranger could use the form to check which usernames exist.
        if self._errors and "invite_code" in self._errors:
            self._errors = ErrorDict({"invite_code": self._errors["invite_code"]})

    def save(self, commit=True):
        with transaction.atomic():
            if User.objects.filter(is_active=True).count() >= settings.ROOM_MAX_MEMBERS:
                raise forms.ValidationError("ظرفیت چت‌روم پر است.")

            user = super().save(commit=True)

            # Mark the invite as used only if nobody else did it first.
            # The UPDATE ... WHERE used_at IS NULL is atomic in the database,
            # so two people with the same code cannot both sign up.
            claimed = Invite.usable().filter(pk=self.invite.pk).update(
                used_at=timezone.now(), used_by=user,
            )
            if claimed != 1:
                raise forms.ValidationError(INVALID_INVITE)  # rolls back the user too
        return user
