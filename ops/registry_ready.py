"""Bounded readiness check in Distribution's private network namespace."""

import http.client
import sys
import time


def ready():
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        conn = http.client.HTTPConnection("127.0.0.1", 5000, timeout=0.5)
        try:
            conn.request("GET", "/v2/")
            response = conn.getresponse()
            if (
                response.status == 200
                and response.getheader("Docker-Distribution-Api-Version")
                == "registry/2.0"
            ):
                return True
        except (OSError, http.client.HTTPException):
            pass
        finally:
            conn.close()
        time.sleep(0.1)
    return False


if __name__ == "__main__" and not ready():
    sys.exit("Private Distribution listener did not become ready.")
