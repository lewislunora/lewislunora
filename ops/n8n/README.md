# n8n（免費自架）

```bash
cp .env.example .env
# 編輯 .env 設定強密碼
docker compose up -d
# http://127.0.0.1:5678
```

不要把 n8n 直接裸露到公網；要手機連請優先走 Tailscale。
