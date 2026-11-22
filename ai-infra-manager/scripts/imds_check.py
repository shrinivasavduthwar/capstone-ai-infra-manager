"""Can this pod reach the EC2 instance metadata endpoint? Prints REACHABLE or BLOCKED (never prints credentials)."""
import urllib.request

try:
    req = urllib.request.Request("http://169.254.169.254/latest/api/token", method="PUT",
                                 headers={"X-aws-ec2-metadata-token-ttl-seconds": "60"})
    urllib.request.urlopen(req, timeout=4).read()
    print("REACHABLE")
except Exception as e:
    print(f"BLOCKED ({type(e).__name__})")
