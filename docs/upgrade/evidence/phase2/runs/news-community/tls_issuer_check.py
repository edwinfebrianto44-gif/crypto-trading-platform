"""Shows which certificate issuer the dev PC network presents for hosts that failed TLS verification.
If the issuer is a Fortinet/FortiGate CA, the host is being intercepted/blocked by the network filter (not a site problem)."""
import socket
import ssl
import sys

HOSTS = sys.argv[1:] or ["www.coindesk.com", "cointelegraph.com", "www.theblock.co", "decrypt.co", "bitcoinmagazine.com",
                         "cryptoslate.com", "blockworks.co", "thedefiant.io", "blog.kraken.com", "status.coinbase.com",
                         "status.kraken.com", "cryptopanic.com", "www.kontan.co.id", "rss.kontan.co.id", "www.dlnews.com", "protos.com"]

for host in HOSTS:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((host, 443), timeout=10) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as ssock:
                der = ssock.getpeercert(binary_form=True)
        # decode issuer without extra deps
        import tempfile, os
        pem = ssl.DER_cert_to_PEM_cert(der)
        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".pem") as f:
            f.write(pem)
            p = f.name
        info = ssl._ssl._test_decode_cert(p)  # type: ignore[attr-defined]
        os.unlink(p)
        issuer = ", ".join("=".join(x[0]) for x in info.get("issuer", ()))
        print(f"{host}: issuer={issuer}")
    except Exception as e:  # noqa: BLE001
        print(f"{host}: {type(e).__name__}: {e}")
