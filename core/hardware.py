"""Read-only host data. No device identifiers are transmitted externally."""
import platform,os,shutil
from pathlib import Path
def snapshot(root):
    info={"Host":platform.system()+" • "+platform.machine(),"CPU threads":os.cpu_count(),"Project drive free":f"{shutil.disk_usage(root).free/2**30:.1f} GiB"}
    try:info["1 min load"]=round(os.getloadavg()[0],2)
    except (OSError,AttributeError):pass
    try:
        ram=Path('/proc/meminfo').read_text().split('MemAvailable:')[1].split()[0]
        info["Memory available"]=f"{int(ram)/1048576:.2f} GiB"
    except (OSError,ValueError,IndexError):pass
    try:
        temp=Path('/sys/class/thermal/thermal_zone0/temp').read_text()
        info["Thermal zone 0"]=f"{float(temp)/1000:.1f} °C"
    except (OSError,ValueError):pass
    return info
