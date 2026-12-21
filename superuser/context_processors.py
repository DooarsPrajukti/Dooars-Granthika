from .models import STAFF_PERMISSION_KEYS, STAFF_PERMISSION_DEFINITIONS, STAFF_ACCESS_PRESETS


def staff_permissions(request):
    """
    Expose requesting_staff and effective permission flags to templates
    for authenticated superusers and company staff members.
    """
    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated:
        return {}

    presets_json = {
        pkey: [k for k, v in pdata['perms'].items() if v]
        for pkey, pdata in STAFF_ACCESS_PRESETS.items()
    }
    presets_json['none'] = []

    if user.is_superuser:
        return {
            'requesting_staff': None,
            'staff_perms': {k: True for k in STAFF_PERMISSION_KEYS},
            'staff_permission_definitions': STAFF_PERMISSION_DEFINITIONS,
            'staff_access_presets': STAFF_ACCESS_PRESETS,
            'staff_access_presets_json': presets_json,
        }

    staff = getattr(user, 'staff_profile', None)
    if staff is not None:
        return {
            'requesting_staff': staff,
            'staff_perms': staff.effective_permissions,
            'staff_permission_definitions': STAFF_PERMISSION_DEFINITIONS,
            'staff_access_presets': STAFF_ACCESS_PRESETS,
            'staff_access_presets_json': presets_json,
        }

    return {
        'requesting_staff': None,
        'staff_perms': {k: False for k in STAFF_PERMISSION_KEYS},
        'staff_permission_definitions': STAFF_PERMISSION_DEFINITIONS,
        'staff_access_presets': STAFF_ACCESS_PRESETS,
        'staff_access_presets_json': presets_json,
    }
