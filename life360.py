import httpx
import logging

logger = logging.getLogger("vesta.life360")

import subprocess
import json

class life360:
    """
    Life360 API client using system 'curl' to bypass Cloudflare TLS fingerprinting.
    """
    def __init__(self, email=None, password=None, token=None):
        self.email = email
        self.password = password
        self.token = token
        self.base_url = "https://api.life360.com/v3"
        # Alternative Tile integration token that sometimes bypasses the "Client not valid" error
        self.client_token = "cFJFcXVnYWJSZXRyZTRFc3RldGhlcnVmcmVQdW1hbUV4dWNyRUh1YzpwM01BcXVyZVRydVl1ZVRoZXF1YWNyZVRydUM1cnVwRWF4dWVwaGF0"

    def login(self):
        if self.token:
            return True
        
        url = f"{self.base_url}/oauth2/token.json"
        headers = [
            "-H", "Accept: application/json",
            "-H", f"Authorization: Basic {self.client_token}",
            "-H", "User-Agent: Life360/23.41.0 (iPhone; iOS 17.0.2; Scale/3.00)",
            "-H", "Content-Type: application/x-www-form-urlencoded",
        ]
        data = [
            "-d", f"grant_type=password&username={self.email}&password={self.password}"
        ]
        
        try:
            # Use curl instead of httpx to avoid TLS fingerprinting
            cmd = ["curl", "-s", "-X", "POST", url] + headers + data
            result = subprocess.run(cmd, capture_output=True, text=True)
            
            if result.returncode == 0:
                try:
                    resp_json = json.loads(result.stdout)
                    if "access_token" in resp_json:
                        self.token = resp_json["access_token"]
                        logger.info("Life360 login successful via curl.")
                        return True
                    else:
                        logger.error(f"Life360 login failed (curl): {result.stdout[:500]}")
                        return False
                except json.JSONDecodeError:
                    logger.error(f"Failed to parse curl output: {result.stdout[:500]}")
                    return False
            else:
                logger.error(f"Curl command failed: {result.stderr}")
                return False
        except Exception as e:
            logger.error(f"Life360 curl exception: {e}")
            return False

    def get_circles(self):
        if not self.token:
            if not self.login(): return []
        
        url = f"{self.base_url}/circles"
        cmd = ["curl", "-s", "-H", f"Authorization: Bearer {self.token}", "-H", "Accept: application/json", url]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True)
            if result.returncode == 0:
                return json.loads(result.stdout).get("circles", [])
        except: pass
        return []

    def get_circle_members(self, circle_id):
        if not self.token:
            if not self.login(): return []
            
        url = f"{self.base_url}/circles/{circle_id}/members"
        cmd = ["curl", "-s", "-H", f"Authorization: Bearer {self.token}", "-H", "Accept: application/json", url]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True)
            if result.returncode == 0:
                return json.loads(result.stdout).get("members", [])
        except: pass
        return []
