#!/usr/bin/env bash
# 云服务器上一键构建并启动(在项目根目录执行: bash deploy/deploy.sh)
set -euo pipefail
cd "$(dirname "$0")/.."

[ -f .env ] || { echo "!! 缺少根目录 .env (cp .env.production.example .env 后填写)"; exit 1; }

echo "==> 构建镜像并启动"
# 不加 --pull: 基础镜像已用镜像站手工拉取并 tag 为原名, --pull 会再去 Docker Hub 核对导致卡死
docker compose build
docker compose up -d

echo "==> 等待 API 健康"
for i in $(seq 1 30); do
  if docker compose exec -T api python -c \
     "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/healthz', timeout=3)" 2>/dev/null; then
    echo "API OK"; break
  fi
  [ "$i" = 30 ] && { echo "!! API 未就绪, 查看: docker compose logs api"; exit 1; }
  sleep 2
done

echo "==> 表结构检查(首次启动由 initdb.d 自动执行 migrations/sql)"
docker compose exec -T db psql -U billcount -d billcount -tAc \
  "SELECT count(*) FROM information_schema.tables WHERE table_schema='public'"

echo "==> 容器内闭环冒烟: dev 登录 → 带 JWT 查流水"
OUT=$(docker compose exec -T api python - <<'PY'
import json, urllib.request as u, urllib.error as ue
def call(method, path, body=None, token=None):
    req = u.Request("http://127.0.0.1:8000"+path, method=method,
                    data=json.dumps(body).encode() if body is not None else None,
                    headers={"Content-Type": "application/json",
                             **({"Authorization": "Bearer "+token} if token else {})})
    return json.loads(u.urlopen(req, timeout=10).read())
try:
    tok = call("POST", "/api/v1/auth/login", {"code": "dev:smoke"})["token"]
except ue.HTTPError as e:
    msg = e.read().decode("utf-8", "ignore")
    if e.code == 400 and ("40029" in msg or "40013" in msg):
        # 微信凭证已启用 → dev 通道按设计关闭; 40029 本身证明微信 API 连通正常
        print("smoke SKIP: 生产登录模式(dev 后门已关), 微信API连通 OK; 登录链路请用微信开发者工具真机验证")
        raise SystemExit(0)
    raise
assert tok, "no token"
assert call("GET", "/api/v1/transactions", token=tok) == {"items": [], "limit": 50, "offset": 0}
assert call("PUT", "/api/v1/budgets", {"category": "ALL", "amount": 5000}, tok)["amount"] == 5000.0
print("smoke OK")
PY
)
echo "$OUT"

echo "完成。nginx 挂了 profile=proxy 默认不启(联调走 api 的 8000 直连)。"
echo "域名+证书(deploy/certs/fullchain.pem+privkey.pem)就绪后启动反向代理:"
echo "  docker compose --profile proxy up -d   # 需确保宿主机 80/443 空闲"
echo "验证: curl -s https://你的域名/api/v1/... # 需已配 DNS+证书"
echo "查看日志: docker compose logs -f api"
