import ctypes
import time
import urllib.error
import urllib.parse
import urllib.request
import json

RENDER_URL = "https://你的服務名稱.onrender.com"  # 換成你的 Render 網址
ADMIN_TOKEN = "ndhu_admin_2026"               # 跟 Render 環境變數一致
POLL_INTERVAL = 0.6                           # 輪詢間隔（秒）

VK_F1 = 0x70
KEYEVENTF_KEYUP = 0x0002
user32 = ctypes.WinDLL("user32", use_last_error=True)


def press_f1_once():
    user32.keybd_event(VK_F1, 0, 0, 0)
    time.sleep(0.05)
    user32.keybd_event(VK_F1, 0, KEYEVENTF_KEYUP, 0)


def pull_once():
    params = urllib.parse.urlencode({"admin_token": ADMIN_TOKEN})
    url = f"{RENDER_URL.rstrip('/')}/api/pull_credits?{params}"
    req = urllib.request.Request(url, method="POST")
    with urllib.request.urlopen(req, timeout=8) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        credits = int(data.get("credits", 0))
        for _ in range(credits):
            press_f1_once()
            time.sleep(0.15)
        if credits > 0:
            print(f"已從雲端領取並送出 {credits} 次 F1")


if __name__ == "__main__":
    print(f"開始監聽 {RENDER_URL} 的待投道數...")
    while True:
        try:
            pull_once()
        except Exception as e:
            print("輪詢中或暫時無法連線：", e)
        time.sleep(POLL_INTERVAL)