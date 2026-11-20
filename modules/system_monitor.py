import platform
import time
from typing import Any
import psutil


class SystemMonitor:
    def __init__(self) -> None:
        self._last_net = psutil.net_io_counters()
        self._last_time = time.time()

    def get_telemetry(self) -> dict[str, Any]:
        now = time.time()
        elapsed = max(now - self._last_time, 0.1)
        net = psutil.net_io_counters()

        down_kbps = round(((net.bytes_recv - self._last_net.bytes_recv) / 1024) / elapsed, 1)
        up_kbps = round(((net.bytes_sent - self._last_net.bytes_sent) / 1024) / elapsed, 1)
        self._last_net = net
        self._last_time = now

        cpu_percent = psutil.cpu_percent(interval=None)
        vm = psutil.virtual_memory()
        disk = psutil.disk_usage("/")

        battery_info = {"percent": None, "plugged": None}
        try:
            batt = psutil.sensors_battery()
            if batt:
                battery_info = {"percent": round(batt.percent, 1), "plugged": batt.power_plugged}
        except Exception:
            pass

        temp_c = None
        try:
            if hasattr(psutil, "sensors_temperatures"):
                temps = psutil.sensors_temperatures()
                for entries in temps.values():
                    if entries:
                        temp_c = round(entries[0].current, 1)
                        break
        except Exception:
            pass

        uptime_sec = int(now - psutil.boot_time())
        hours, rem = divmod(uptime_sec, 3600)
        minutes, _ = divmod(rem, 60)

        processes: list[dict[str, Any]] = []
        for proc in psutil.process_iter(["pid", "name", "cpu_percent", "memory_percent"]):
            try:
                info = proc.info
                if info["name"]:
                    processes.append(
                        {
                            "pid": info["pid"],
                            "name": info["name"][:24],
                            "cpu": round(info["cpu_percent"] or 0.0, 1),
                            "mem": round(info["memory_percent"] or 0.0, 1),
                        }
                    )
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        processes.sort(key=lambda x: (x["cpu"], x["mem"]), reverse=True)

        return {
            "os": f"{platform.system()} {platform.release()}",
            "cpu_percent": cpu_percent,
            "cpu_cores": psutil.cpu_count(logical=True),
            "ram_percent": vm.percent,
            "ram_used_gb": round(vm.used / (1024**3), 2),
            "ram_total_gb": round(vm.total / (1024**3), 2),
            "disk_percent": disk.percent,
            "disk_free_gb": round(disk.free / (1024**3), 1),
            "battery": battery_info,
            "net_down_kbps": max(0.0, down_kbps),
            "net_up_kbps": max(0.0, up_kbps),
            "uptime": f"{hours}h {minutes}m",
            "temperature_c": temp_c,
            "top_processes": processes[:6],
        }
