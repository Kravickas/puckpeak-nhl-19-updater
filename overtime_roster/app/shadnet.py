"""The app's ShadNet client lives in overtime_core.shadnet (the server checks league admins with it too); this name
stays so the app's imports and tests keep working: it is the same module."""
import sys

from overtime_core import shadnet as _shared

sys.modules[__name__] = _shared
