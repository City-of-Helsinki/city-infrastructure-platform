from auditlog.registry import auditlog
from django.conf import settings
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from city_furniture.models.common import CityFurnitureDeviceTypeIcon
from traffic_control.signal_utils import delete_icon_files_on_row_delete, generate_pngs_on_svg_save


@receiver(post_save, sender=CityFurnitureDeviceTypeIcon)
def generate_city_furniture_device_type_icon_pngs(instance, **_kwargs):
    """
    Generates PNG files based on the uploaded SVG file after the model is saved.
    This process is asynchronous and non-blocking for the user.
    """
    generate_pngs_on_svg_save(instance=instance, png_folder=settings.CITY_FURNITURE_DEVICE_TYPE_PNG_ICON_DESTINATION)


@receiver(post_delete, sender=CityFurnitureDeviceTypeIcon)
def delete_city_furniture_device_type_icon_files(instance, **_kwargs):
    """
    Deletes the SVG and associated PNG files from storage after the model is deleted.
    This process is asynchronous and non-blocking for the user.
    """
    delete_icon_files_on_row_delete(
        instance=instance, png_folder=settings.CITY_FURNITURE_DEVICE_TYPE_PNG_ICON_DESTINATION
    )


# ============================================================================
# Audit log signal registration
# This must happen here in signals.py, not at module level in models files,
# to ensure proper initialization in multi-backend environments
# ============================================================================


def register_auditlog_signals():
    """
    Register custom audit log signals and auditlog models.
    Called during app initialization in apps.py ready() method.
    """
    from city_furniture.models.furniture_signpost import (
        FurnitureSignpostPlan,
        FurnitureSignpostPlanFile,
        FurnitureSignpostReal,
        FurnitureSignpostRealFile,
        FurnitureSignpostRealOperation,
    )
    from traffic_control.signal_utils import class_and_pk_label, create_auditlog_signals_for_parent_model

    # Register custom signals BEFORE auditlog.register()
    create_auditlog_signals_for_parent_model(FurnitureSignpostPlanFile, "furniture_signpost_plan")
    create_auditlog_signals_for_parent_model(FurnitureSignpostRealFile, "furniture_signpost_real")
    create_auditlog_signals_for_parent_model(FurnitureSignpostRealOperation, "furniture_signpost_real")
    # Furniture signpost __str__ has free text and needs the device type, so label the child by class and pk
    create_auditlog_signals_for_parent_model(FurnitureSignpostPlan, "parent", child_label=class_and_pk_label)
    create_auditlog_signals_for_parent_model(FurnitureSignpostReal, "parent", child_label=class_and_pk_label)
    create_auditlog_signals_for_parent_model(FurnitureSignpostPlan, "mount_plan", child_label=class_and_pk_label)
    create_auditlog_signals_for_parent_model(FurnitureSignpostReal, "mount_real", child_label=class_and_pk_label)

    # Register models with auditlog AFTER our custom signals
    auditlog.register(FurnitureSignpostPlan)
    auditlog.register(FurnitureSignpostPlanFile)
    auditlog.register(FurnitureSignpostReal)
    auditlog.register(FurnitureSignpostRealFile)
    auditlog.register(FurnitureSignpostRealOperation)


# NOTE: Do NOT call register_auditlog_signals() here at module level!
# It will be called from apps.py ready() method after all models are loaded.
