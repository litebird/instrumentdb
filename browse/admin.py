from django import forms
from django.contrib import admin
from django.contrib.admin.helpers import ActionForm
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.models import User
from allauth.account.models import EmailAddress
from .models import Entity, Quantity, DataFile, FormatSpecification, Release


class AssignReleaseForm(ActionForm):
    release = forms.ModelChoiceField(
        queryset=Release.objects.all(),
        required=False,
        label="Release to add files to",
    )


@admin.action(description="Add selected files to the chosen release")
def assign_to_release(modeladmin, request, queryset):
    release = modeladmin.action_form.base_fields["release"].clean(
        request.POST.get("release")
    )
    if release:
        release.data_files.add(*queryset)


@admin.action(description="Remove selected files from the chosen release")
def remove_from_release(modeladmin, request, queryset):
    release = Release.objects.filter(pk=request.POST.get("release")).first()
    if release:
        release.data_files.remove(*queryset)


@admin.register(DataFile)
class DataFileAdmin(admin.ModelAdmin):
    list_per_page = 100
    actions = [assign_to_release, remove_from_release]
    action_form = AssignReleaseForm


admin.site.unregister(User)


@admin.register(User)
class CustomUserAdmin(UserAdmin):
    list_display = (
        "username",
        "email",
        "is_staff",
        "is_active",
        "email_confirmed",
    )

    @admin.display(boolean=True, description="Email confirmed")
    def email_confirmed(self, obj):
        return EmailAddress.objects.filter(
            user=obj,
            email=obj.email,
            verified=True,
        ).exists()


admin.site.register(Entity)
admin.site.register(Quantity)
admin.site.register(FormatSpecification)
admin.site.register(Release)
