"""Public home page: which snap modes are working right now."""
import time

from django.shortcuts import render

from core.health import check_engine_health
from core.models import ModeRouteMapping

_MODE_ORDER = [mode for mode, _ in ModeRouteMapping.MODE_CHOICES]


def home(request):
    modes = []
    for mapping in ModeRouteMapping.objects.filter(
        is_active=True
    ).select_related("engine"):
        ok = mapping.engine.is_active and check_engine_health(mapping.engine)["healthy"]
        modes.append(
            {
                "name": mapping.mode,
                "ok": ok,
                "state_label": "operational" if ok else "down",
            }
        )
    modes.sort(key=lambda m: _MODE_ORDER.index(m["name"]))

    down = [m for m in modes if not m["ok"]]
    if not modes:
        summary, tone = "No modes configured", "unknown"
    elif down:
        summary, tone = f"{len(down)} of {len(modes)} modes down", "bad"
    else:
        summary, tone = "All modes operational", "ok"

    return render(
        request,
        "home.html",
        {
            "modes": modes,
            "summary": summary,
            "tone": tone,
            "ts": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()),
        },
    )
