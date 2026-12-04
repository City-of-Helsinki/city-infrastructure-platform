from datetime import datetime, timedelta
from typing import Optional

import pytest
from django.contrib.admin.sites import AdminSite
from django.contrib.auth.models import Permission
from django.contrib.messages.storage.fallback import FallbackStorage
from django.test import Client, RequestFactory
from django.urls import reverse
from django.utils import timezone
from social_django.models import UserSocialAuth

from traffic_control.tests.factories import UserDeactivationStatusFactory, UserFactory
from users.admin import AuthenticationTypeFilter, ReactivatedFilter, UserAdmin
from users.models import User, UserDeactivationStatus


@pytest.mark.django_db
class TestAuthenticationTypeFilter:
    """Tests for AuthenticationTypeFilter in user admin."""

    def test_lookups(self):
        """Test that filter provides correct lookup options."""
        filter_instance = AuthenticationTypeFilter(None, {}, User, UserAdmin)
        lookups = filter_instance.lookups(None, None)
        assert len(lookups) == 4
        lookup_values = [item[0] for item in lookups]
        assert "local" in lookup_values
        assert "oidc" in lookup_values
        assert "both" in lookup_values
        assert "none" in lookup_values

    def test_queryset_filter_local(self):
        """Test filtering for local-only users."""
        # Create users with different auth types
        user_local = UserFactory(username="local_user")
        user_local.set_password("SecureP@ssw0rd123")
        user_local.save()

        user_oidc = UserFactory(username="oidc_user")
        user_oidc.set_unusable_password()
        user_oidc.save()
        UserSocialAuth.objects.create(user=user_oidc, provider="tunnistamo", uid="oidc-uid")

        user_both = UserFactory(username="both_user")
        user_both.set_password("SecureP@ssw0rd456")
        user_both.save()
        UserSocialAuth.objects.create(user=user_both, provider="tunnistamo", uid="both-uid")

        # Test filter - need to create proper admin instance and request
        factory = RequestFactory()
        request = factory.get("/admin/users/user/", {"auth_type": "local"})
        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)
        # The params dict tracks which params are used by filters
        params = request.GET.copy()
        filter_instance = AuthenticationTypeFilter(request, params, User, user_admin)
        # Only query the test users we created
        test_users = User.objects.filter(username__in=["local_user", "oidc_user", "both_user"])
        queryset = filter_instance.queryset(request, test_users)
        usernames = list(queryset.values_list("username", flat=True))

        assert "local_user" in usernames
        assert "oidc_user" not in usernames
        assert "both_user" not in usernames

    def test_queryset_filter_oidc(self):
        """Test filtering for OIDC-only users."""
        # Create users with different auth types
        user_local = UserFactory(username="local_user")
        user_local.set_password("SecureP@ssw0rd123")
        user_local.save()

        user_oidc = UserFactory(username="oidc_user")
        user_oidc.set_unusable_password()
        user_oidc.save()
        UserSocialAuth.objects.create(user=user_oidc, provider="tunnistamo", uid="oidc-uid")

        user_both = UserFactory(username="both_user")
        user_both.set_password("SecureP@ssw0rd456")
        user_both.save()
        UserSocialAuth.objects.create(user=user_both, provider="tunnistamo", uid="both-uid")

        # Test filter - need to create proper admin instance and request
        factory = RequestFactory()
        request = factory.get("/admin/users/user/", {"auth_type": "oidc"})
        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)
        # The params dict tracks which params are used by filters
        params = request.GET.copy()
        filter_instance = AuthenticationTypeFilter(request, params, User, user_admin)
        # Only query the test users we created
        test_users = User.objects.filter(username__in=["local_user", "oidc_user", "both_user"])
        queryset = filter_instance.queryset(request, test_users)
        usernames = list(queryset.values_list("username", flat=True))

        assert "local_user" not in usernames
        assert "oidc_user" in usernames
        assert "both_user" not in usernames

    def test_queryset_filter_both(self):
        """Test filtering for users with both auth methods."""
        # Create users with different auth types
        user_local = UserFactory(username="local_user")
        user_local.set_password("SecureP@ssw0rd123")
        user_local.save()

        user_oidc = UserFactory(username="oidc_user")
        user_oidc.set_unusable_password()
        user_oidc.save()
        UserSocialAuth.objects.create(user=user_oidc, provider="tunnistamo", uid="oidc-uid")

        user_both = UserFactory(username="both_user")
        user_both.set_password("SecureP@ssw0rd456")
        user_both.save()
        UserSocialAuth.objects.create(user=user_both, provider="tunnistamo", uid="both-uid")

        # Test filter - need to create proper admin instance and request
        factory = RequestFactory()
        request = factory.get("/admin/users/user/", {"auth_type": "both"})
        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)
        # The params dict tracks which params are used by filters
        params = request.GET.copy()
        filter_instance = AuthenticationTypeFilter(request, params, User, user_admin)
        # Only query the test users we created
        test_users = User.objects.filter(username__in=["local_user", "oidc_user", "both_user"])
        queryset = filter_instance.queryset(request, test_users)
        usernames = list(queryset.values_list("username", flat=True))

        assert "local_user" not in usernames
        assert "oidc_user" not in usernames
        assert "both_user" in usernames

    def test_queryset_filter_none(self):
        """Test filtering for users with no auth methods."""
        # Create users with different auth types
        user_local = UserFactory(username="local_user")
        user_local.set_password("SecureP@ssw0rd123")
        user_local.save()

        user_none = UserFactory(username="none_user")
        user_none.set_unusable_password()
        user_none.save()

        # Test filter - need to create proper admin instance and request
        factory = RequestFactory()
        request = factory.get("/admin/users/user/", {"auth_type": "none"})
        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)
        # The params dict tracks which params are used by filters
        params = request.GET.copy()
        filter_instance = AuthenticationTypeFilter(request, params, User, user_admin)
        # Only query the test users we created
        test_users = User.objects.filter(username__in=["local_user", "none_user"])
        queryset = filter_instance.queryset(request, test_users)
        usernames = list(queryset.values_list("username", flat=True))

        assert "local_user" not in usernames
        assert "none_user" in usernames


@pytest.mark.django_db
class TestUserAdmin:
    """Tests for UserAdmin display and functionality."""

    def test_auth_type_display_local(self):
        """Test auth_type_display method for local-only user."""
        user = UserFactory()
        user.set_password("SecureP@ssw0rd123")
        user.save()

        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)
        display = user_admin.auth_type_display(user)

        assert "Local" in display
        assert "red" in display

    def test_auth_type_display_oidc(self):
        """Test auth_type_display method for OIDC-only user."""
        user = UserFactory()
        user.set_unusable_password()
        user.save()
        UserSocialAuth.objects.create(user=user, provider="tunnistamo", uid="test-uid")

        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)
        display = user_admin.auth_type_display(user)

        assert "Azure AD" in display
        assert "green" in display

    def test_auth_type_display_both(self):
        """Test auth_type_display method for user with both auth methods."""
        user = UserFactory()
        user.set_password("SecureP@ssw0rd123")
        user.save()
        UserSocialAuth.objects.create(user=user, provider="tunnistamo", uid="test-uid")

        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)
        display = user_admin.auth_type_display(user)

        assert "Both" in display
        assert "chocolate" in display

    def test_auth_type_display_none(self):
        """Test auth_type_display method for user with no auth methods."""
        user = UserFactory()
        user.set_unusable_password()
        user.save()

        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)
        display = user_admin.auth_type_display(user)

        assert "None" in display

    def test_get_queryset_prefetches_social_auth(self):
        """Test that get_queryset prefetches social_auth for optimization."""
        factory = RequestFactory()
        request = factory.get("/admin/users/user/")
        request.user = UserFactory(is_staff=True, is_superuser=True)

        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)
        queryset = user_admin.get_queryset(request)

        # Check that prefetch_related was called
        # _prefetch_related_lookups can contain strings or Prefetch objects
        prefetch_lookups = queryset._prefetch_related_lookups
        assert "social_auth" in prefetch_lookups or any(
            getattr(p, "prefetch_to", None) == "social_auth" for p in prefetch_lookups
        )

    def test_auth_type_in_list_display(self):
        """Test that auth_type_display is in list_display."""
        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)

        assert "auth_type_display" in user_admin.list_display

    def test_auth_type_in_readonly_fields(self, rf, admin_user):
        """Test that auth_type_display is in readonly_fields."""
        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)

        request = rf.get("/")
        request.user = admin_user
        readonly_fields = user_admin.get_readonly_fields(request)

        assert "auth_type_display" in readonly_fields

    def test_auth_filter_in_list_filter(self):
        """Test that AuthenticationTypeFilter is in list_filter."""
        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)

        assert AuthenticationTypeFilter in user_admin.list_filter


@pytest.mark.django_db
class TestReactivatedFilter:
    """Tests for ReactivatedFilter in user admin."""

    def test_lookups(self):
        """Test that filter provides correct lookup options for reactivation dates."""
        filter_instance = ReactivatedFilter(None, {}, User, UserAdmin)
        lookups = filter_instance.lookups(None, None)

        assert len(lookups) == 3
        lookup_values = [item[0] for item in lookups]
        assert "30" in lookup_values
        assert "90" in lookup_values
        assert "180" in lookup_values

    def test_queryset_filter_last_30_days(self):
        """Test filtering for users reactivated in last 30 days."""
        now = timezone.now()

        # Create users reactivated at different times
        user_recent = UserFactory(username="recent_user")
        user_recent.reactivated_at = now - timedelta(days=15)
        user_recent.save()

        user_old = UserFactory(username="old_user")
        user_old.reactivated_at = now - timedelta(days=60)
        user_old.save()

        user_no_reactivation = UserFactory(username="no_reactivation")
        user_no_reactivation.save()

        # Test filter
        factory = RequestFactory()
        request = factory.get("/admin/users/user/", {"reactivated": "30"})
        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)
        params = request.GET.copy()
        filter_instance = ReactivatedFilter(request, params, User, user_admin)

        test_users = User.objects.filter(username__in=["recent_user", "old_user", "no_reactivation"])
        queryset = filter_instance.queryset(request, test_users)
        usernames = list(queryset.values_list("username", flat=True))

        assert "recent_user" in usernames
        assert "old_user" not in usernames
        assert "no_reactivation" not in usernames

    def test_queryset_filter_last_90_days(self):
        """Test filtering for users reactivated in last 90 days."""
        now = timezone.now()

        user_60_days = UserFactory(username="user_60")
        user_60_days.reactivated_at = now - timedelta(days=60)
        user_60_days.save()

        user_120_days = UserFactory(username="user_120")
        user_120_days.reactivated_at = now - timedelta(days=120)
        user_120_days.save()

        # Test filter
        factory = RequestFactory()
        request = factory.get("/admin/users/user/", {"reactivated": "90"})
        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)
        params = request.GET.copy()
        filter_instance = ReactivatedFilter(request, params, User, user_admin)

        test_users = User.objects.filter(username__in=["user_60", "user_120"])
        queryset = filter_instance.queryset(request, test_users)
        usernames = list(queryset.values_list("username", flat=True))

        assert "user_60" in usernames
        assert "user_120" not in usernames

    def test_queryset_filter_last_180_days(self):
        """Test filtering for users reactivated in last 180 days."""
        now = timezone.now()

        user_100_days = UserFactory(username="user_100")
        user_100_days.reactivated_at = now - timedelta(days=100)
        user_100_days.save()

        user_200_days = UserFactory(username="user_200")
        user_200_days.reactivated_at = now - timedelta(days=200)
        user_200_days.save()

        # Test filter
        factory = RequestFactory()
        request = factory.get("/admin/users/user/", {"reactivated": "180"})
        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)
        params = request.GET.copy()
        filter_instance = ReactivatedFilter(request, params, User, user_admin)

        test_users = User.objects.filter(username__in=["user_100", "user_200"])
        queryset = filter_instance.queryset(request, test_users)
        usernames = list(queryset.values_list("username", flat=True))

        assert "user_100" in usernames
        assert "user_200" not in usernames

    def test_queryset_no_filter_returns_all(self):
        """Test that no filter value returns all users."""
        now = timezone.now()

        user1 = UserFactory(username="user1")
        user1.reactivated_at = now - timedelta(days=10)
        user1.save()

        user2 = UserFactory(username="user2")
        user2.save()

        # Test filter without value
        factory = RequestFactory()
        request = factory.get("/admin/users/user/")
        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)
        params = request.GET.copy()
        filter_instance = ReactivatedFilter(request, params, User, user_admin)

        test_users = User.objects.filter(username__in=["user1", "user2"])
        queryset = filter_instance.queryset(request, test_users)

        assert queryset.count() == test_users.count()


@pytest.mark.django_db
class TestReactivateSelectedUsersAction:
    """Tests for the reactivate_selected_users admin action."""

    def test_reactivate_users_as_superuser(self):
        """Test that superuser can reactivate selected users."""
        # Create deactivated users
        user1 = UserFactory(username="inactive1")
        user1.email = "user1@example.com"
        user1.is_active = False
        user1.save()

        user2 = UserFactory(username="inactive2")
        user2.email = "user2@example.com"
        user2.is_active = False
        user2.save()

        # Create UserDeactivationStatus for them
        UserDeactivationStatus.objects.create(user=user1, deactivated_at=timezone.now() - timedelta(days=10))
        UserDeactivationStatus.objects.create(user=user2, deactivated_at=timezone.now() - timedelta(days=5))

        # Create superuser and request
        superuser = UserFactory(username="superuser", is_staff=True, is_superuser=True)
        superuser.is_superuser = True
        superuser.save()

        factory = RequestFactory()
        request = factory.post("/admin/users/user/")
        request.user = superuser

        # Add message storage (required for admin actions)
        setattr(request, "session", {})
        messages = FallbackStorage(request)
        setattr(request, "_messages", messages)

        # Execute action
        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)
        queryset = User.objects.filter(id__in=[user1.id, user2.id])
        user_admin.reactivate_selected_users(request, queryset)

        # Verify users are reactivated
        user1.refresh_from_db()
        user2.refresh_from_db()

        assert user1.is_active is True
        assert user2.is_active is True
        assert user1.reactivated_at is not None
        assert user2.reactivated_at is not None

        # Verify deactivation statuses are deleted
        assert not UserDeactivationStatus.objects.filter(user=user1).exists()
        assert not UserDeactivationStatus.objects.filter(user=user2).exists()

    @pytest.mark.django_db
    @pytest.mark.parametrize("was_active", [True, False], ids=["was_active", "was_inactive"])
    @pytest.mark.parametrize("is_active", [True, False], ids=["is_active", "is_inactive"])
    @pytest.mark.parametrize("is_superuser", [True, False], ids=["superuser", "not_superuser"])
    def test_save_model_affects_deactivation_status(self, rf, admin_user, was_active, is_active, is_superuser):
        target_user = UserFactory.create(is_active=was_active)
        if not was_active:
            UserDeactivationStatus.objects.create(user=target_user, deactivated_at=timezone.now() - timedelta(days=5))
        assert UserDeactivationStatus.objects.filter(user=target_user).exists() is not was_active  # Sanity check

        admin_user.is_superuser = is_superuser
        admin_user.save()

        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)

        target_user.is_active = is_active
        request = rf.post("/")
        request.user = admin_user
        request.session = {}
        request._messages = FallbackStorage(request)
        user_admin.save_model(request, obj=target_user, form=None, change=True)
        messages = list(request._messages)
        target_user.refresh_from_db()

        # Figure out how the test case should fork
        is_active_flipped = is_active != was_active
        is_operation_permitted = admin_user.has_activation_status_change_permission() or not is_active_flipped

        # Check for expected result is_active value, request warning message
        if is_operation_permitted:
            assert len(messages) == 0, "The user update was authorized, so there should have been no error messages."
            # Note: if not is_active_flipped, then is_active == was_active, so the assertion below still holds true
            assert target_user.is_active == is_active, "User update permitted, so should have new is_active value."
        else:
            assert len(messages) == 1, "The user update was rejected, so there should have been an error message."
            assert target_user.is_active == was_active, "The user update rejected, should have old is_active value."
            assert (
                "You don't have permission to edit user activation status" in messages[0].message
            ), "Should have complained about permission to flip user activation status."

        # Resolve expectation of UserDeactivationStatus
        if admin_user.has_activation_status_change_permission():
            # If the user has permission, the user should always be able to set activation status
            should_deactivation_status_exist = not is_active
        else:
            # If the user doesn't have permission for it, the old activation status should always be preserved
            should_deactivation_status_exist = not was_active
        assert UserDeactivationStatus.objects.filter(user=target_user).exists() == should_deactivation_status_exist

    def test_reactivate_users_sets_timestamp(self):
        """Test that reactivation sets the reactivated_at timestamp."""
        user = UserFactory(username="inactive_user")
        user.is_active = False
        user.save()

        before_reactivation = timezone.now()

        superuser = UserFactory(username="superuser", is_staff=True, is_superuser=True)
        superuser.is_superuser = True
        superuser.save()

        factory = RequestFactory()
        request = factory.post("/admin/users/user/")
        request.user = superuser
        setattr(request, "session", {})
        messages = FallbackStorage(request)
        setattr(request, "_messages", messages)

        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)
        queryset = User.objects.filter(id=user.id)
        user_admin.reactivate_selected_users(request, queryset)

        user.refresh_from_db()

        assert user.reactivated_at is not None
        assert user.reactivated_at >= before_reactivation
        assert user.reactivated_at <= timezone.now()

    def test_reactivate_users_deletes_deactivation_status(self):
        """Test that reactivation deletes UserDeactivationStatus."""
        user = UserFactory(username="inactive_user")
        user.is_active = False
        user.save()

        UserDeactivationStatus.objects.create(
            user=user,
            one_month_email_sent_at=timezone.now() - timedelta(days=40),
            one_week_email_sent_at=timezone.now() - timedelta(days=17),
            one_day_email_sent_at=timezone.now() - timedelta(days=11),
            deactivated_at=timezone.now() - timedelta(days=10),
        )

        assert UserDeactivationStatus.objects.filter(user=user).exists()

        superuser = UserFactory(username="superuser", is_staff=True, is_superuser=True)
        superuser.is_superuser = True
        superuser.save()

        factory = RequestFactory()
        request = factory.post("/admin/users/user/")
        request.user = superuser
        setattr(request, "session", {})
        messages = FallbackStorage(request)
        setattr(request, "_messages", messages)

        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)
        queryset = User.objects.filter(id=user.id)
        user_admin.reactivate_selected_users(request, queryset)

        # Verify status was deleted
        assert not UserDeactivationStatus.objects.filter(user=user).exists()

    def test_reactivate_users_handles_no_deactivation_status(self):
        """Test that reactivation works even if no UserDeactivationStatus exists."""
        user = UserFactory(username="inactive_user")
        user.is_active = False
        user.save()

        # No UserDeactivationStatus created

        superuser = UserFactory(username="superuser", is_staff=True, is_superuser=True)
        superuser.is_superuser = True
        superuser.save()

        factory = RequestFactory()
        request = factory.post("/admin/users/user/")
        request.user = superuser
        setattr(request, "session", {})
        messages = FallbackStorage(request)
        setattr(request, "_messages", messages)

        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)
        queryset = User.objects.filter(id=user.id)

        # Should not raise an error
        user_admin.reactivate_selected_users(request, queryset)

        user.refresh_from_db()
        assert user.is_active is True
        assert user.reactivated_at is not None

    def test_non_superuser_cannot_reactivate(self):
        """Test that non-superuser cannot reactivate users."""
        user = UserFactory(username="inactive_user")
        user.is_active = False
        user.save()

        # Create regular staff user (not superuser)
        staff_user = UserFactory(username="staff", is_staff=True)
        staff_user.is_staff = True
        staff_user.is_superuser = False
        staff_user.save()

        factory = RequestFactory()
        request = factory.post("/admin/users/user/")
        request.user = staff_user
        setattr(request, "session", {})
        messages = FallbackStorage(request)
        setattr(request, "_messages", messages)

        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)
        queryset = User.objects.filter(id=user.id)
        user_admin.reactivate_selected_users(request, queryset)

        # User should still be inactive
        user.refresh_from_db()
        assert user.is_active is False
        assert user.reactivated_at is None

    def test_reactivate_action_shows_success_message(self):
        """Test that reactivation shows success message with count."""
        users = []
        for i in range(3):
            user = UserFactory(username=f"user{i}")
            user.email = f"user{i}@example.com"
            user.is_active = False
            user.save()
            users.append(user)

        superuser = UserFactory(username="superuser", is_staff=True, is_superuser=True)
        superuser.is_superuser = True
        superuser.save()

        factory = RequestFactory()
        request = factory.post("/admin/users/user/")
        request.user = superuser
        setattr(request, "session", {})
        messages = FallbackStorage(request)
        setattr(request, "_messages", messages)

        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)
        queryset = User.objects.filter(username__in=[u.username for u in users])
        user_admin.reactivate_selected_users(request, queryset)

        # Check that success message was added
        message_list = list(messages)
        assert len(message_list) > 0
        assert "3" in str(message_list[0])
        assert "reactivated" in str(message_list[0]).lower()

    @pytest.mark.parametrize(
        "make_superuser, expected_in_readonly",
        [
            (True, False),
            (False, True),
        ],
    )
    def test_is_active_readonly_on_admin_page(self, client, make_superuser, expected_in_readonly):
        acting_user = UserFactory.create(is_staff=True, is_superuser=make_superuser)
        target_user = UserFactory.create()

        # Need to ensure non-superuser admins will have the required permissions to edit a user
        change_perm = Permission.objects.get(codename="change_user", content_type__app_label="users")
        view_perm = Permission.objects.get(codename="view_user", content_type__app_label="users")
        acting_user.user_permissions.add(change_perm, view_perm)

        # Login and fetch the admin page
        client.force_login(acting_user)
        url = reverse("admin:users_user_change", args=[target_user.pk])
        response = client.get(url)
        assert response.status_code == 200

        admin_form = response.context["adminform"]
        assert ("is_active" in admin_form.readonly_fields) is expected_in_readonly


@pytest.mark.django_db
class TestUserAdminDeactivationFields:
    """Tests for deactivation-related admin fields and display."""

    def test_reactivated_at_in_readonly_fields(self, rf, admin_user):
        """Test that reactivated_at is in readonly_fields."""
        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)

        request = rf.get("/")
        request.user = admin_user
        readonly_fields = user_admin.get_readonly_fields(request)

        assert "reactivated_at" in readonly_fields

    def test_reactivated_at_in_list_display(self):
        """Test that reactivated_at is in list_display."""
        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)

        assert "reactivated_at" in user_admin.list_display

    def test_reactivated_at_in_fieldsets(self):
        """Test that reactivated_at appears in fieldsets."""
        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)

        # Check fieldsets contain reactivated_at
        all_fields = []
        for fieldset in user_admin.fieldsets:
            if "fields" in fieldset[1]:
                all_fields.extend(fieldset[1]["fields"])

        assert "reactivated_at" in all_fields

    def test_reactivated_filter_in_list_filter(self):
        """Test that ReactivatedFilter is in list_filter."""
        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)

        assert ReactivatedFilter in user_admin.list_filter

    def test_reactivate_action_in_actions(self):
        """Test that reactivate_selected_users is in actions."""
        admin_site = AdminSite()
        user_admin = UserAdmin(User, admin_site)

        assert "reactivate_selected_users" in user_admin.actions


@pytest.mark.django_db
@pytest.mark.parametrize(
    "make_superuser, expected_in_readonly",
    [
        (True, False),
        (False, True),
    ],
)
def test_is_superuser_readonly_on_admin_page(client, make_superuser, expected_in_readonly):
    acting_user = UserFactory.create(is_staff=True, is_superuser=make_superuser)
    target_user = UserFactory.create()

    # Need to ensure non-superuser admins will have the required permissions to edit a user
    change_perm = Permission.objects.get(codename="change_user", content_type__app_label="users")
    view_perm = Permission.objects.get(codename="view_user", content_type__app_label="users")
    acting_user.user_permissions.add(change_perm, view_perm)

    # Login and fetch the admin page
    client.force_login(acting_user)
    url = reverse("admin:users_user_change", args=[target_user.pk])
    response = client.get(url)
    assert response.status_code == 200

    admin_form = response.context["adminform"]
    assert ("is_superuser" in admin_form.readonly_fields) is expected_in_readonly


@pytest.mark.django_db
@pytest.mark.parametrize(
    "existing_deactivated_at",
    (None, timezone.now() - timedelta(days=3650)),
    ids=["status_from_warning_emails", "stale_status"],
)
def test_save_model_sets_deactivation_time_to_now(
    rf: RequestFactory, admin_user: User, existing_deactivated_at: Optional[datetime]
) -> None:
    target_user = UserFactory(is_active=True)
    one_month_email_sent_at = timezone.now() - timedelta(days=30)
    UserDeactivationStatusFactory(
        user=target_user, deactivated_at=existing_deactivated_at, one_month_email_sent_at=one_month_email_sent_at
    )
    request = rf.post("/")
    request.user = admin_user
    request.session = {}
    request._messages = FallbackStorage(request)
    target_user.is_active = False
    before_save = timezone.now()

    UserAdmin(User, AdminSite()).save_model(request, obj=target_user, form=None, change=True)

    status = UserDeactivationStatus.objects.get(user=target_user)
    assert status.deactivated_at >= before_save
    assert status.one_month_email_sent_at == one_month_email_sent_at


@pytest.mark.django_db
def test_add_user_in_admin_creates_user(admin_client: Client) -> None:
    password = "Kall3Kall3!12"

    response = admin_client.post(
        reverse("admin:users_user_add"),
        {"username": "new_user", "usable_password": "true", "password1": password, "password2": password},
    )

    assert response.status_code == 302
    assert User.objects.filter(username="new_user").exists()


@pytest.mark.django_db
def test_user_list_search_finds_user_by_id(admin_client: Client) -> None:
    """An id copied from the anonymization run log or command output finds the user."""
    user = UserFactory(username="searched_user")
    UserFactory(username="other_user")

    response = admin_client.get(reverse("admin:users_user_changelist"), {"q": str(user.pk)})

    assert list(response.context["cl"].result_list) == [user]


@pytest.mark.django_db
def test_admin_password_change_hides_posted_passwords_from_error_reports(admin_client: Client) -> None:
    user = UserFactory(username="target_user")

    response = admin_client.post(
        reverse("admin:auth_user_password_change", args=[user.pk]),
        {"password1": "Kall3Kall3!12", "password2": "Kall3Kall3!12", "usable_password": "true"},
    )

    assert response.wsgi_request.sensitive_post_parameters == "__ALL__"
