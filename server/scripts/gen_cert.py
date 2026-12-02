import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
from pathlib import Path
import socket
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.config import get_settings


def _collect_private_ipv4() -> list[str]:
    ips: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addr = info[4][0]
            ip_obj = ipaddress.ip_address(addr)
            if ip_obj.is_private and not ip_obj.is_loopback:
                ips.add(addr)
    except OSError:
        pass

    try:
        out = subprocess.check_output(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "(Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -ne '127.0.0.1' }).IPAddress",
            ],
            text=True,
            timeout=5,
        )
        for line in out.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                ip_obj = ipaddress.ip_address(line)
                if ip_obj.is_private and not ip_obj.is_loopback:
                    ips.add(line)
            except ValueError:
                continue
    except Exception:
        pass
    return sorted(ips)


def generate_cert(force: bool = False) -> Path:
    settings = get_settings()
    certs_dir = settings.certs_dir
    certs_dir.mkdir(parents=True, exist_ok=True)
    key_path = certs_dir / "server.key"
    crt_path = certs_dir / "server.crt"

    if crt_path.exists() and key_path.exists() and not force:
        cert = x509.load_pem_x509_certificate(crt_path.read_bytes())
        sha256 = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()
        print(f"憑證已存在，略過產生（使用 --force 覆寫）。SHA-256: {sha256}")
        return crt_path

    private_key = ec.generate_private_key(ec.SECP256R1())
    hostname = socket.gethostname()
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, hostname or "lostfound-server"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "LostFound Local"),
        ]
    )

    san_entries: list[x509.GeneralName] = [
        x509.DNSName("localhost"),
        x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
    ]
    if hostname:
        san_entries.append(x509.DNSName(hostname))

    for ip_str in _collect_private_ipv4():
        san_entries.append(x509.IPAddress(ipaddress.ip_address(ip_str)))

    if settings.PUBLIC_IP.strip():
        try:
            san_entries.append(x509.IPAddress(ipaddress.ip_address(settings.PUBLIC_IP.strip())))
        except ValueError:
            pass

    if settings.WAN_HOST.strip():
        san_entries.append(x509.DNSName(settings.WAN_HOST.strip()))

    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=825))
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(private_key, hashes.SHA256())
    )

    key_path.write_bytes(
        private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    crt_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    sha256 = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()
    print(f"已產生憑證：{crt_path}")
    print(f"SHA-256: {sha256}")
    return crt_path


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    generate_cert(force=args.force)
