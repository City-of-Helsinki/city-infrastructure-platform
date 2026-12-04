from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Optional

from django import forms
from django.contrib import admin
from django.contrib.admin import helpers
from django.contrib.admin.utils import unquote
from django.contrib.auth.admin import GroupAdmin as BaseGroupAdmin, UserAdmin as BaseUserAdmin
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models as django_models, router, transaction
from django.db.models import Exists, OuterRef
from django.http import HttpRequest, HttpResponse
from django.template.loader import render_to_string
from django.template.response import TemplateResponse
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.formats import localize
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy as _
from django.views.decorators.debug import sensitive_post_parameters
from social_django.models import UserSocialAuth

from traffic_control.admin.operational_area import GroupOperationalAreaInline
from traffic_control.admin.responsible_entity import GroupResponsibleEntityInline

from .enums import UserAnonymizationSkipReason, UserAnonymizationSource
from .models import User, UserAnonymizationRun, UserDeactivationStatus
from .services.anonymization import get_inactive_users_without_deactivation_time, get_skip_reason, run_anonymization


class AuthenticationTypeFilter(admin.SimpleListFilter):
    """
    Filter users by their authentication type (Local, Azure AD, Both, or None).
    """

    title = _("authentication type")
    parameter_name = "auth_type"

    def lookups(self, request, model_admin):
        """
        Define filter options.

        Args:
            request: The current request object.
            model_admin: The model admin instance.

        Returns:
            list: List of tuples (value, label) for filter options.
        """
        return [
            ("local", _("Local")),
            ("oidc", _("Azure AD")),
            ("both", _("Both")),
            ("none", _("None")),
        ]

    def queryset(self, request, queryset):
        """
        Filter queryset based on selected authentication type.

        Args:
            request: The current request object.
            queryset: The queryset to filter.

        Returns:
            QuerySet: Filtered queryset based on authentication type.
        """
        value = self.value()
        if not value:
            return queryset

        # Annotate queryset with has_oidc field
        has_social_auth = Exists(UserSocialAuth.objects.filter(user=OuterRef("pk"), provider="tunnistamo"))
        queryset = queryset.annotate(has_oidc=has_social_auth)

        if value == "local":
            # Password only: has usable password AND no social auth
            return queryset.filter(has_oidc=False).exclude(password__startswith="!")

        if value == "oidc":
            # Azure AD only: has social auth AND no usable password
            return queryset.filter(has_oidc=True, password__startswith="!")

        if value == "both":
            # Both: has social auth AND has usable password
            return queryset.filter(has_oidc=True).exclude(password__startswith="!")

        if value == "none":
            # Neither: no social auth AND no usable password
            return queryset.filter(has_oidc=False, password__startswith="!")

        return queryset


class ReactivatedFilter(admin.SimpleListFilter):
    """
    Filter users by their reactivation date.
    """

    title = _("reactivated")
    parameter_name = "reactivated"

    def lookups(self, request: django_models.QuerySet, model_admin: admin.ModelAdmin) -> list[tuple[str, str]]:
        """
        Define filter options.

        Args:
            request: The current request object.
            model_admin: The model admin instance.

        Returns:
            list: List of tuples (value, label) for filter options.
        """
        return [
            ("30", _("Last 30 days")),
            ("90", _("Last 90 days")),
            ("180", _("Last 180 days")),
        ]

    def queryset(self, request: django_models.QuerySet, queryset: django_models.QuerySet) -> django_models.QuerySet:
        """
        Filter queryset based on selected reactivation timeframe.

        Args:
            request: The current request object.
            queryset: The queryset to filter.

        Returns:
            QuerySet: Filtered queryset based on reactivation date.
        """
        value = self.value()
        if not value:
            return queryset

        days = int(value)
        cutoff_date = timezone.now() - timedelta(days=days)
        return queryset.filter(reactivated_at__gte=cutoff_date)


class DeactivationStageFilter(admin.SimpleListFilter):
    """
    Filter users by their deactivation warning stage.

    Shows users who are in different stages of the deactivation workflow:
    - 30-day warning sent (150+ days inactive)
    - 7-day warning sent (173+ days inactive)
    - 1-day warning sent (179+ days inactive)
    - Deactivated (180+ days inactive)
    """

    title = _("deactivation stage")
    parameter_name = "deactivation_stage"

    def lookups(self, request, model_admin):
        """
        Define filter options for deactivation stages.

        Args:
            request: The current request object.
            model_admin: The model admin instance.

        Returns:
            list: List of tuples (value, label) for filter options.
        """
        return [
            ("30_day", _("30-day warning sent")),
            ("7_day", _("7-day warning sent")),
            ("1_day", _("1-day warning sent")),
            ("deactivated", _("Deactivated")),
        ]

    def queryset(self, request, queryset):
        """
        Filter queryset based on selected deactivation stage.

        Args:
            request: The current request object.
            queryset: The queryset to filter.

        Returns:
            QuerySet: Filtered queryset based on deactivation stage.
        """
        from users.models import UserDeactivationStatus

        value = self.value()
        if not value:
            return queryset

        # Subquery to check if user has deactivation status
        has_status = UserDeactivationStatus.objects.filter(user=OuterRef("pk"))

        if value == "30_day":
            # Users with 30-day warning sent but not yet 7-day warning
            return queryset.filter(
                Exists(has_status.filter(one_month_email_sent_at__isnull=False, one_week_email_sent_at__isnull=True))
            )
        elif value == "7_day":
            # Users with 7-day warning sent but not yet 1-day warning
            return queryset.filter(
                Exists(has_status.filter(one_week_email_sent_at__isnull=False, one_day_email_sent_at__isnull=True))
            )
        elif value == "1_day":
            # Users with 1-day warning sent but not yet deactivated
            return queryset.filter(
                Exists(has_status.filter(one_day_email_sent_at__isnull=False, deactivated_at__isnull=True))
            )
        elif value == "deactivated":
            # Users who have been deactivated
            return queryset.filter(Exists(has_status.filter(deactivated_at__isnull=False)))

        return queryset


class DeactivationTimeFilter(admin.SimpleListFilter):
    """Filters the inactive users who have no deactivation time, so anonymization never selects them."""

    title = _("deactivation time")
    parameter_name = "deactivation_time"
    MISSING = "missing"

    def lookups(self, request: HttpRequest, model_admin: admin.ModelAdmin) -> list[tuple[str, str]]:
        """Returns the filter options.

        Args:
            request (HttpRequest): The current request.
            model_admin (admin.ModelAdmin): The model admin.

        Returns:
            list[tuple[str, str]]: The option values and labels.
        """
        return [(self.MISSING, _("Inactive without deactivation time"))]

    def queryset(self, request: HttpRequest, queryset: django_models.QuerySet) -> django_models.QuerySet:
        """Limits the users to the inactive ones without a deactivation time when that option is selected.

        Args:
            request (HttpRequest): The current request.
            queryset (QuerySet): The users to filter.

        Returns:
            QuerySet: The filtered users.
        """
        if self.value() != self.MISSING:
            return queryset
        return queryset.filter(pk__in=get_inactive_users_without_deactivation_time().values("pk"))


def _get_posted_action(request: HttpRequest) -> Optional[str]:
    """Returns the name of the admin action that a changelist POST runs, chosen as ``ModelAdmin.response_action`` does.

    The changelist has an action select above and below the list, and Django runs the one that the ``index`` field
    points to. Without a valid one, the form validates the last posted value.

    Args:
        request (HttpRequest): The current POST request.

    Returns:
        Optional[str]: The action name, or None if the request posts no action.
    """
    actions = request.POST.getlist("action")
    try:
        index = int(request.POST.get("index", 0))
    except ValueError:
        index = 0
    try:
        return actions[index]
    except IndexError:
        return actions[-1] if actions else None


class UserAdmin(BaseUserAdmin):
    fieldsets = (
        [
            (None, {"fields": ("username",)}),
        ]
        + [fieldset for fieldset in BaseUserAdmin.fieldsets if "password" not in fieldset[1]["fields"]]
        + [
            (
                _("Authentication Type"),
                {
                    "fields": ("auth_type_display",),
                },
            ),
            (_("Additional user information"), {"fields": ("additional_information",)}),
            (
                _("Activity Tracking"),
                {
                    "fields": ("last_api_use",),
                    "description": _(
                        "Track user's API usage activity. This field is automatically updated when the user uses the "
                        "API."
                    ),
                },
            ),
            (
                _("Reactivation"),
                {
                    "fields": ("reactivated_at",),
                },
            ),
            (
                _("Anonymization"),
                {
                    "fields": ("anonymized_at",),
                },
            ),
            (
                _("Admin Notifications"),
                {
                    "fields": ("receives_admin_notification_emails",),
                    "description": _(
                        "Configure whether this user receives admin notification emails about "
                        "user deactivations and system events."
                    ),
                },
            ),
            (
                _("Operational area"),
                {
                    "fields": (
                        "bypass_operational_area",
                        "operational_areas",
                    )
                },
            ),
            (
                _("Responsible Entity"),
                {
                    "fields": (
                        "bypass_responsible_entity",
                        "responsible_entities",
                    )
                },
            ),
            (_("Relations table"), {"fields": ("show_relations_table",)}),
        ]
    )
    filter_horizontal = BaseUserAdmin.filter_horizontal + (
        "operational_areas",
        "responsible_entities",
    )
    list_display = (
        "username",
        "auth_type_display",
        "email",
        "first_name",
        "last_name",
        "last_login_highlighted",
        "last_api_use",
        "reactivated_at",
        "receives_admin_notification_emails",
        "is_active",
        "is_staff",
        "is_superuser",
    )
    # The id is searchable, so an id from the anonymization run log or command output finds the user
    search_fields = BaseUserAdmin.search_fields + ("id",)
    list_filter = BaseUserAdmin.list_filter + (
        AuthenticationTypeFilter,
        ReactivatedFilter,
        DeactivationStageFilter,
        DeactivationTimeFilter,
        "anonymized_at",
    )

    def get_queryset(self, request):
        """
        Optimize queryset by prefetching social_auth relationships.

        Args:
            request: The current request object.

        Returns:
            QuerySet: Optimized queryset with prefetched social_auth.
        """
        queryset = super().get_queryset(request)
        return queryset.prefetch_related("social_auth")

    @admin.display(description=_("Authentication Type"))
    def auth_type_display(self, obj: User) -> str:
        """
        Display authentication type with color coding.

        Args:
            obj (User): The user instance.

        Returns:
            str: HTML formatted authentication type with color.
        """
        text, color = obj.get_auth_type()
        if color:
            return format_html('<span style="color: {};">{}</span>', color, text)
        return text

    def get_readonly_fields(self, request: HttpRequest, obj: Optional[User] = None) -> list[str]:
        """Returns the read-only fields, limiting some edit permissions to superusers.

        https://docs.djangoproject.com/en/5.2/ref/contrib/admin/#django.contrib.admin.ModelAdmin.get_readonly_fields

        Args:
            request (HttpRequest): The current request.
            obj (Optional[User]): The user being changed, or None when adding a user.

        Returns:
            list[str]: The names of the read-only fields.
        """
        readonly_fields = [
            "auth_type_display",
            "last_api_use",
            "reactivated_at",
            "anonymized_at",
            "show_relations_table",
        ]
        # Make it impossible to edit username in already-existing users. Will become dead code when/if user adding via
        # admin is blocked
        if obj:
            readonly_fields.append("username")
        # Check permissions to toggle is_active, is_superuser flags
        if not request.user.has_activation_status_change_permission():
            readonly_fields.append("is_active")
        if not request.user.is_superuser:
            readonly_fields.append("is_superuser")
        return readonly_fields

    @admin.display(description=_("last login"), ordering="last_login")
    def last_login_highlighted(self, obj: User):
        """
        The last login time of the User is highlighted if it was too long ago and the User is "active".
        """
        last_login = obj.last_login
        is_active = obj.is_active

        if not isinstance(last_login, datetime):
            return last_login

        time_since_last_login = timezone.now() - last_login

        # TODO: Time threshold could be configurable
        if is_active and time_since_last_login > timedelta(days=365):
            message = _("User is active, but last login was %(days)d days ago" % {"days": time_since_last_login.days})
            localized_last_login = localize(timezone.localtime(last_login))

            return format_html(
                '<span title="{}", style="color: var(--error-fg);">{}</span>',
                message,
                localized_last_login,
            )
        else:
            return last_login

    @admin.display(description=_("Relations table"))
    def show_relations_table(self, obj: User):
        # Bail out early if the object is unsaved
        if not obj.pk:
            return _("Save the user first to view relations.")

        # Add fields we are not interested to list in here
        excluded_fields = {
            "auth_token",
            "deactivation_status",
            "social_auth",
            "logentry",
            "sessions",
            "userobjectpermission",
        }

        groups = defaultdict(list)

        for field in obj._meta.get_fields():
            # Skip non-relation fields, relations with missing related_model (GenericForeignKey) or excluded_fields
            if not field.is_relation or not field.related_model or field.name in excluded_fields:
                continue

            # Skip outgoing relations, these are likely just going to be other fields in the user detail page
            if field.concrete or not field.auto_created:
                continue

            # For incoming relations, the query param is the name of the remote ForeignKey field
            query_param = field.remote_field.name

            # Don't link to relations where the reverse query name is disabled ('+')
            # Docs: https://docs.djangoproject.com/en/5.2/ref/models/fields/#django.db.models.ForeignKey.related_name
            skip_link = query_param.endswith("+")

            # Skip models wth no registered model admin
            related_meta = field.related_model._meta
            try:
                query = {query_param: obj.pk}
                if query_param == "deleted_by":
                    query["soft_deleted"] = 1
                url = reverse(f"admin:{related_meta.app_label}_{related_meta.model_name}_changelist", query=query)
            except NoReverseMatch:
                url = None

            if skip_link:
                url = None

            # Grouping
            app_name = related_meta.app_config.verbose_name.title()
            model_name = related_meta.verbose_name.title()

            # soft_deleted has to be omitted from the filter query as it breaks the filter on some models
            count = field.field.model.objects.filter(**{query_param: obj.pk}).count()

            groups[(app_name, model_name)].append({"text": f"{query_param} ({count})", "url": url})

        # Bail out early if empty state
        if not groups:
            return _("No relations found.")

        # Sort groups case-insensitively by App Name, then Model Name
        sorted_keys = sorted(groups.keys(), key=lambda k: (k[0].lower(), k[1].lower()))
        max_relations = max(len(groups[k]) for k in sorted_keys)

        # Table rows assembly
        row_data = []
        for app_name, mod_name in sorted_keys:
            columns = sorted(groups[(app_name, mod_name)], key=lambda x: x["text"].lower())

            row_data.append(
                {
                    "app": app_name,
                    "model": mod_name,
                    "columns": columns,
                    "missing_cols": max_relations - len(columns),
                }
            )

        context = {
            "max_relations": max_relations,
            "rows": row_data,
        }

        return render_to_string("admin/users/user/relations_table.html", context)

    def save_model(self, request: HttpRequest, obj: User, form: Optional[forms.ModelForm], change: bool) -> None:
        """Saves a user, and updates the deactivation status if the ``is_active`` flag was changed on the change form.

        The user row is locked and read again, so an anonymization that runs at the same time can't be overwritten:
        the save waits for it to finish, and is refused if the user was anonymized after the form was opened.

        See https://docs.djangoproject.com/en/5.2/ref/contrib/admin/#django.contrib.admin.ModelAdmin.save_model

        Args:
            request (HttpRequest): The current request.
            obj (User): The user to save.
            form (Optional[forms.ModelForm]): The submitted form.
            change (bool): True if an existing user is changed, False if a new user is added.

        Raises:
            PermissionDenied: If the user has been anonymized.
        """
        with transaction.atomic():
            if change:
                self._prepare_change(request, obj)
            super().save_model(request, obj, form, change)

    def _prepare_change(self, request: HttpRequest, obj: User) -> None:
        """Locks the changed user, refuses changing an anonymized user and updates the deactivation status.

        Args:
            request (HttpRequest): The current request.
            obj (User): The changed user, not saved yet.

        Raises:
            PermissionDenied: If the user has been anonymized. This rolls back the whole request, including the
                related objects saved after the user.
        """
        old_obj = User.objects.select_for_update().get(pk=obj.pk)
        if old_obj.is_anonymized:
            raise PermissionDenied(_("An anonymized user can't be changed."))
        self._evaluate_activation_status_update(request, obj, old_obj)

    def _evaluate_activation_status_update(self, request: HttpRequest, obj: User, old_obj: User) -> None:
        """Creates or deletes the deactivation status if the activation status of the user is changed.

        If the requesting user may not change the activation status, the change of the flag is reverted and a warning
        is shown. Otherwise the user has a ``UserDeactivationStatus`` if and only if the user is deactivated.

        Args:
            request (HttpRequest): The current request.
            obj (User): The changed user, not saved yet.
            old_obj (User): The user as it is in the database.
        """
        is_active_new = obj.is_active
        is_active_old = old_obj.is_active

        # Don't touch anything else if we didn't flip the activation status
        if is_active_new == is_active_old:
            return

        # Reject is_active changes if we don't have permission to change, send error message
        if not request.user.has_activation_status_change_permission():
            obj.is_active = is_active_old
            self.message_user(
                request,
                _("You don't have permission to edit user activation status."),
                level="warning",
            )
            return

        # If we can go ahead with flipping the activation status, ensure the existence of a UserDeactivationStatu if
        # and only if the user is getting deactivated. The deactivation time is always set to now: a status row may
        # already exist without it (warning emails were sent) or with an old one, and the anonymization 10 years
        # later is counted from it.
        if is_active_new:
            obj.reactivated_at = timezone.now()
            self._guarantee_deactivation_status_deletion(obj)
        else:
            UserDeactivationStatus.objects.update_or_create(user=obj, defaults={"deactivated_at": timezone.now()})

    @method_decorator(sensitive_post_parameters())
    def user_change_password(self, request: HttpRequest, id: str, form_url: str = "") -> HttpResponse:
        """Shows and saves the admin password change form of a user, with the user row locked while saving.

        The form saves the whole user. Without the lock, an anonymization that finishes between reading the user and
        saving it would be undone: the old personal data would be written back. The row is locked before Django's
        view reads the user, so the view sees a finished anonymization and refuses the change, and an anonymization
        that starts later waits until the password is saved.

        Args:
            request (HttpRequest): The current request.
            id (str): The quoted primary key of the user.
            form_url (str): The URL the form is posted to.

        Returns:
            HttpResponse: The response of Django's password change view.
        """
        with transaction.atomic(using=router.db_for_write(self.model)):
            if request.method == "POST":
                self._lock_user_row(unquote(id))
            return super().user_change_password(request, id, form_url)

    @staticmethod
    def _lock_user_row(object_id: str) -> None:
        """Locks the user row until the end of the transaction.

        A malformed id locks nothing, and Django's view then answers 404.

        Args:
            object_id (str): The primary key of the user.
        """
        try:
            list(User.objects.select_for_update().filter(pk=object_id).values_list("pk", flat=True))
        except (ValidationError, ValueError):
            pass

    @admin.action(permissions=["change"], description=_("Reactivate selected users"))
    def reactivate_selected_users(self, request: HttpRequest, queryset: django_models.QuerySet) -> None:
        """Admin action to reactivate the selected users.

        Sets ``is_active=True`` and the ``reactivated_at`` time, and deletes the deactivation status of each user.
        Only users with the activation status change permission can run it. Anonymized users are skipped.

        Args:
            request (HttpRequest): The current request.
            queryset (QuerySet): The selected users.
        """
        if not request.user.has_activation_status_change_permission():
            return

        count = 0
        with transaction.atomic():
            # Locked and filtered on the current rows, so a user who is being anonymized is skipped after it finishes
            users = User.objects.select_for_update().filter(pk__in=queryset.values("pk"), anonymized_at__isnull=True)
            for user in users:
                user.is_active = True
                user.reactivated_at = timezone.now()
                user.save(update_fields=["is_active", "reactivated_at"])
                self._guarantee_deactivation_status_deletion(user)

                count += 1

        anonymized_count = queryset.filter(anonymized_at__isnull=False).count()
        if anonymized_count:
            self.message_user(
                request,
                _("Skipped %(count)d anonymized user(s). An anonymized user can't be reactivated.")
                % {"count": anonymized_count},
                level="warning",
            )
        self.message_user(
            request,
            _("Successfully reactivated %(count)d user(s).") % {"count": count},
            level="success",
        )

    @staticmethod
    def _guarantee_deactivation_status_deletion(user: User):
        # Delete deactivation status if exists
        # Note: Signal may have already deleted it when reactivated_at was set
        try:
            if hasattr(user, "deactivation_status"):
                user.deactivation_status.delete()
        except (AttributeError, ValueError):
            # Already deleted by signal or doesn't exist
            pass

    def has_change_permission(self, request: HttpRequest, obj: Optional[User] = None) -> bool:
        """Denies changing an anonymized user, so its data and rights can't be restored.

        The change page of an anonymized user is shown read-only, and saving a change form that was opened before the
        anonymization is refused.

        Args:
            request (HttpRequest): The current request.
            obj (Optional[User]): The user being changed, or None for the user list.

        Returns:
            bool: False for an anonymized user, otherwise the default permission.
        """
        if obj is not None and obj.is_anonymized:
            return False
        return super().has_change_permission(request, obj)

    @method_decorator(transaction.non_atomic_requests)
    def changelist_view(self, request: HttpRequest, extra_context: Optional[dict] = None) -> HttpResponse:
        """Shows the user list, and runs the anonymize action outside the request transaction.

        The anonymize action commits each user in its own transaction, and its run log entry must be kept even if the
        run fails. Under ``ATOMIC_REQUESTS`` an error would roll back the whole run log entry. Every other request,
        such as the other actions and the list editing, runs in one transaction as ``ATOMIC_REQUESTS`` would.

        Args:
            request (HttpRequest): The current request.
            extra_context (Optional[dict]): Extra template context.

        Returns:
            HttpResponse: The response of the user list.
        """
        if request.method == "POST" and _get_posted_action(request) == "anonymize_selected_users":
            return super().changelist_view(request, extra_context)
        with transaction.atomic(using=router.db_for_write(self.model)):
            return super().changelist_view(request, extra_context)

    def has_anonymize_permission(self, request: HttpRequest) -> bool:
        """Allows only superusers to anonymize users.

        Args:
            request (HttpRequest): The current request.

        Returns:
            bool: True if the requesting user is a superuser.
        """
        return request.user.is_superuser

    @admin.action(permissions=["anonymize"], description=_("Anonymize selected users"))
    def anonymize_selected_users(
        self, request: HttpRequest, queryset: django_models.QuerySet
    ) -> Optional[TemplateResponse]:
        """Admin action to anonymize the selected users who have been deactivated for 10 years.

        The first request shows a confirmation page that lists the users that will be anonymized and the skipped
        ones. The confirmation posts back all selected users, so the run log records the skipped ones with their
        reason. The confirmed request anonymizes the eligible users and records the run in the anonymization run log.

        Args:
            request (HttpRequest): The current request.
            queryset (QuerySet): The selected users.

        Returns:
            Optional[TemplateResponse]: The confirmation page, or None to return to the user list after anonymizing.
        """
        now = timezone.now()
        users = list(queryset.select_related("deactivation_status").order_by("username"))
        skipped = [(user, get_skip_reason(user, now)) for user in users]
        eligible_users = [user for user, reason in skipped if reason is None]

        if request.POST.get("post") != "yes":
            return self._render_anonymize_confirmation(request, eligible_users, skipped)

        try:
            run = run_anonymization(users, source=UserAnonymizationSource.ADMIN, initiated_by=request.user)
        except Exception:  # The run log entry and the application log record the error
            self.message_user(
                request,
                format_html(
                    str(_('Anonymization failed. See the <a href="{}">anonymization run log</a>.')),
                    reverse("admin:users_useranonymizationrun_changelist"),
                ),
                level="error",
            )
            return None
        self._message_anonymization_result(request, run)
        return None

    def _message_anonymization_result(self, request: HttpRequest, run: UserAnonymizationRun) -> None:
        """Shows the counts of an anonymization run with a link to its run log entry.

        The skipped users are the ones listed as skipped on the confirmation page, and the ones reactivated or
        anonymized after it was shown. A run with skipped users is shown as a warning, and one with failures as an
        error.

        Args:
            request (HttpRequest): The current request.
            run (UserAnonymizationRun): The completed run.
        """
        if run.failed_count:
            level = "error"
        else:
            level = "warning" if run.skipped_count else "success"
        self.message_user(
            request,
            format_html(
                str(_('Anonymized {} user(s), skipped {}, {} failed. See the <a href="{}">anonymization run log</a>.')),
                run.anonymized_count,
                run.skipped_count,
                run.failed_count,
                reverse("admin:users_useranonymizationrun_change", args=[run.pk]),
            ),
            level=level,
        )

    def _render_anonymize_confirmation(
        self,
        request: HttpRequest,
        eligible_users: list[User],
        skipped: list[tuple[User, Optional[UserAnonymizationSkipReason]]],
    ) -> TemplateResponse:
        """Renders the confirmation page of the anonymize action.

        Args:
            request (HttpRequest): The current request.
            eligible_users (list[User]): The selected users that will be anonymized.
            skipped (list[tuple[User, Optional[UserAnonymizationSkipReason]]]): All selected users with their skip
                reason, or None if eligible.

        Returns:
            TemplateResponse: The confirmation page.
        """
        context = {
            **self.admin_site.each_context(request),
            "title": _("Anonymize selected users"),
            "opts": self.model._meta,
            "eligible_users": eligible_users,
            "skipped_users": [(user, reason.label) for user, reason in skipped if reason is not None],
            "selected_users": [user for user, _reason in skipped],
            "action_checkbox_name": helpers.ACTION_CHECKBOX_NAME,
            "media": self.media,
        }
        return TemplateResponse(request, "admin/users/user/anonymize_confirmation.html", context)

    actions = ["reactivate_selected_users", "anonymize_selected_users"]


@admin.register(UserDeactivationStatus)
class UserDeactivationStatusAdmin(admin.ModelAdmin):
    """
    Admin interface for UserDeactivationStatus model.

    Displays deactivation workflow status and email notification history.
    Read-only interface to track the deactivation process.
    """

    list_display = [
        "user",
        "status_display",
        "one_month_email_sent_at",
        "one_week_email_sent_at",
        "one_day_email_sent_at",
        "deactivated_at",
    ]

    list_filter = [
        "deactivated_at",
        "one_month_email_sent_at",
        "one_week_email_sent_at",
        "one_day_email_sent_at",
    ]

    search_fields = [
        "user__username",
        "user__email",
        "user__first_name",
        "user__last_name",
    ]

    readonly_fields = [
        "user",
        "one_month_email_sent_at",
        "one_week_email_sent_at",
        "one_day_email_sent_at",
        "deactivated_at",
        "status_display",
    ]

    ordering = ["-deactivated_at", "-one_day_email_sent_at"]

    date_hierarchy = "deactivated_at"

    def get_queryset(self, request):
        """
        Optimize queryset by selecting related user to avoid N+1 queries.

        Args:
            request: The current request object.

        Returns:
            QuerySet: Optimized queryset with selected user.
        """
        queryset = super().get_queryset(request)
        return queryset.select_related("user")

    @admin.display(description=_("Status"))
    def status_display(self, obj: UserDeactivationStatus) -> str:
        """
        Display the current status with color coding.

        Args:
            obj (UserDeactivationStatus): The deactivation status object.

        Returns:
            str: HTML formatted status string.
        """
        if obj.deactivated_at:
            return mark_safe('<span style="color: red; font-weight: bold;">DEACTIVATED</span>')
        elif obj.one_day_email_sent_at:
            return mark_safe('<span style="color: orange; font-weight: bold;">1-DAY WARNING SENT</span>')
        elif obj.one_week_email_sent_at:
            return mark_safe('<span style="color: #ff9800; font-weight: bold;">7-DAY WARNING SENT</span>')
        elif obj.one_month_email_sent_at:
            return mark_safe('<span style="color: #ffc107;">30-DAY WARNING SENT</span>')
        else:
            return mark_safe('<span style="color: gray;">PENDING</span>')

    def has_add_permission(self, request):
        """
        Disable manual creation - records are created automatically by management command.

        Args:
            request: The current request object.

        Returns:
            bool: Always False to prevent manual creation.
        """
        return False

    def has_delete_permission(self, request, obj=None):
        """
        Only superusers can delete deactivation status records.

        Args:
            request: The current request object.
            obj: The object being checked (optional).

        Returns:
            bool: True if user is superuser, False otherwise.
        """
        return request.user.is_superuser


@admin.register(UserAnonymizationRun)
class UserAnonymizationRunAdmin(admin.ModelAdmin):
    """Read-only admin interface for the user anonymization run log."""

    list_display = (
        "id",
        "started_at",
        "completed_at",
        "source",
        "initiator",
        "status",
        "dry_run",
        "retention_check_skipped",
        "requested_count",
        "anonymized_count",
        "skipped_count",
        "failed_count",
        "without_deactivation_time_count",
    )
    list_filter = ("status", "source", "dry_run", "started_at")
    search_fields = ("id", "initiated_by__username")
    list_select_related = ("initiated_by",)
    ordering = ("-started_at",)
    readonly_fields = (
        "id",
        "started_at",
        "completed_at",
        "source",
        "initiator",
        "status",
        "dry_run",
        "retention_check_skipped",
        "requested_count",
        "anonymized_count",
        "skipped_count",
        "failed_count",
        "without_deactivation_time",
        "anonymized_users_list",
        "skipped_users_list",
        "failures_list",
        "error_message",
    )
    fieldsets = (
        (
            _("Run Information"),
            {
                "fields": (
                    "id",
                    "started_at",
                    "completed_at",
                    "source",
                    "initiator",
                    "status",
                    "dry_run",
                    "retention_check_skipped",
                )
            },
        ),
        (
            _("Anonymization Statistics"),
            {
                "fields": (
                    "requested_count",
                    "anonymized_count",
                    "skipped_count",
                    "failed_count",
                    "without_deactivation_time",
                )
            },
        ),
        (
            _("Users"),
            {
                "fields": (
                    "anonymized_users_list",
                    "skipped_users_list",
                    "failures_list",
                )
            },
        ),
        (_("Error Information"), {"fields": ("error_message",), "classes": ("collapse",)}),
    )

    @admin.display(description=_("Initiated by"), ordering="initiated_by__username")
    def initiator(self, obj: UserAnonymizationRun) -> str:
        """Shows the username of the user who started the run.

        ``str(user)`` is used by default, but helusers returns the name or email, which is empty for many users.

        Args:
            obj (UserAnonymizationRun): The run.

        Returns:
            str: The username, or "-" if the user is not known.
        """
        return obj.initiated_by.username if obj.initiated_by else "-"

    @admin.display(description=_("Anonymized users"))
    def anonymized_users_list(self, obj: UserAnonymizationRun) -> str:
        """Lists the anonymized users, or on a dry run the users that would be anonymized, as links.

        Args:
            obj (UserAnonymizationRun): The run.

        Returns:
            str: HTML list of the users.
        """
        return self._render_user_list([(user_id, "") for user_id in obj.anonymized_users])

    @admin.display(description=_("Skipped users"))
    def skipped_users_list(self, obj: UserAnonymizationRun) -> str:
        """Lists the skipped users as links, with the reason.

        Args:
            obj (UserAnonymizationRun): The run.

        Returns:
            str: HTML list of the users.
        """
        return self._render_user_list(
            [(entry["user_id"], self._skip_reason_label(entry["reason"])) for entry in obj.skipped_users]
        )

    @admin.display(description=_("Failures"))
    def failures_list(self, obj: UserAnonymizationRun) -> str:
        """Lists the users whose anonymization failed as links, with the failed step and error type.

        Args:
            obj (UserAnonymizationRun): The run.

        Returns:
            str: HTML list of the users.
        """
        return self._render_user_list(
            [(entry["user_id"], f"{entry['step']} ({entry['error_type']})") for entry in obj.failures]
        )

    @admin.display(description=_("Inactive users without deactivation time"))
    def without_deactivation_time(self, obj: UserAnonymizationRun) -> str:
        """Shows how many inactive users had no deactivation time, with a link to the current ones.

        The run stores only the number, so the link shows the users as they are now, not as they were in the run.

        Args:
            obj (UserAnonymizationRun): The run.

        Returns:
            str: HTML with the number and the link.
        """
        url = reverse("admin:users_user_changelist")
        return format_html(
            '{} &middot; <a href="{}?{}={}">{}</a>',
            obj.without_deactivation_time_count,
            url,
            DeactivationTimeFilter.parameter_name,
            DeactivationTimeFilter.MISSING,
            _("Show the current users"),
        )

    @staticmethod
    def _skip_reason_label(reason: str) -> str:
        """Returns the translated label of a stored skip reason.

        Args:
            reason (str): The stored skip reason value.

        Returns:
            str: The label, or the stored value if it is not a known reason.
        """
        try:
            return str(UserAnonymizationSkipReason(reason).label)
        except ValueError:
            return reason

    def _render_user_list(self, entries: list[tuple[str, str]]) -> str:
        """Renders users stored by id as links with their current username and deactivation time.

        The run log stores ids only. The usernames are looked up when the page is shown, so an anonymized user shows
        its anonymized username.

        Args:
            entries (list[tuple[str, str]]): User ids with a note to show after each user, or an empty note.

        Returns:
            str: HTML list of the users, or "-" if there are none.
        """
        if not entries:
            return "-"
        users = User.objects.filter(pk__in=[user_id for user_id, _note in entries]).select_related(
            "deactivation_status"
        )
        users_by_id = {str(user.pk): user for user in users}
        items = format_html_join(
            "",
            "<li>{}</li>",
            ((self._user_line(user_id, users_by_id.get(user_id), note),) for user_id, note in entries),
        )
        return format_html('<ul style="margin: 0; padding-left: 1.2em;">{}</ul>', items)

    @staticmethod
    def _user_line(user_id: str, user: Optional[User], note: str) -> str:
        """Renders one user of a run log list.

        Args:
            user_id (str): The stored user id.
            user (Optional[User]): The user, or None if no user has the id any more.
            note (str): Text shown after the user, or an empty string.

        Returns:
            str: HTML of the user: a link with the username, the id, the deactivation time and the note.
        """
        suffix = format_html(" &middot; {}", note) if note else ""
        if user is None:
            return format_html("{} &middot; {}{}", user_id, _("User not found"), suffix)

        status = getattr(user, "deactivation_status", None)
        deactivated_at = (
            localize(timezone.localtime(status.deactivated_at).date()) if status and status.deactivated_at else "-"
        )
        return format_html(
            '<a href="{}">{}</a> &middot; {} &middot; {}: {}{}',
            reverse("admin:users_user_change", args=[user.pk]),
            user.username,
            user_id,
            _("Deactivated at"),
            deactivated_at,
            suffix,
        )

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Disables manual creation of run log entries.

        Args:
            request (HttpRequest): Current admin request.

        Returns:
            bool: Always ``False``.
        """
        return False

    def has_change_permission(self, request: HttpRequest, obj: Optional[Any] = None) -> bool:
        """Disables editing of run log entries.

        Args:
            request (HttpRequest): Current admin request.
            obj (Optional[Any]): Run being viewed, if any.

        Returns:
            bool: Always ``False``.
        """
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Optional[Any] = None) -> bool:
        """Disables deleting run log entries, so the log stays complete.

        Args:
            request (HttpRequest): Current admin request.
            obj (Optional[Any]): Run being viewed, if any.

        Returns:
            bool: Always ``False``.
        """
        return False


admin.site.register(User, UserAdmin)


class GroupAdmin(BaseGroupAdmin):
    inlines = (
        GroupOperationalAreaInline,
        GroupResponsibleEntityInline,
    )


admin.site.unregister(Group)
admin.site.register(Group, GroupAdmin)
