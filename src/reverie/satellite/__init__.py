"""Lightweight optional read-only LAN satellite sensor (`python -m reverie.satellite`)."""

from reverie.satellite.reverie_satellite import collect_local_sample, main, send_heartbeat

__all__ = ["collect_local_sample", "main", "send_heartbeat"]
