import argparse
import subprocess
import sys
import time
import config
from main import send_blackout_wol


def is_reachable(ip):
    res = subprocess.run(
        ["ping", "-c", "1", "-W", "1", ip],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return res.returncode == 0


def main():
    parser = argparse.ArgumentParser(description="Test invio Wake-on-LAN post-blackout verso PC server")
    parser.add_argument("--dry-run", action="store_true", help="Simula senza inviare il pacchetto WOL")
    parser.add_argument("--wait", type=int, default=5, help="Secondi di attesa dopo WOL per ricontrollare il ping")
    args = parser.parse_args()

    ip = getattr(config, "BLACKOUT_WOL_IP", "192.168.1.193")
    mac = getattr(config, "BLACKOUT_WOL_MAC", "00:15:5d:38:01:00")

    print(f"=== TEST BLACKOUT WOL ===")
    print(f"Target IP : {ip}")
    print(f"Target MAC: {mac}")
    print(f"Stato ping prima: {'ONLINE' if is_reachable(ip) else 'OFFLINE'}")

    ok = send_blackout_wol(tracker=None, dry_run=args.dry_run)
    if not ok:
        print("[ERRORE] Invio WOL fallito.")
        sys.exit(1)

    if not args.dry_run and args.wait > 0:
        print(f"Attendo {args.wait}s per verifica ping...")
        time.sleep(args.wait)
        print(f"Stato ping dopo : {'ONLINE' if is_reachable(ip) else 'OFFLINE'}")


if __name__ == "__main__":
    main()
