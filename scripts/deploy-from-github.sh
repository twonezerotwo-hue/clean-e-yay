#!/usr/bin/env bash
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/clean-e-yay}"
BRANCH="${DEPLOY_BRANCH:-main}"
LOCK_FILE="${DEPLOY_LOCK_FILE:-/tmp/clean-e-yay-deploy.lock}"

exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  echo "deploy already running"
  exit 1
fi

cd "$APP_DIR"

# op_deploy (1 Aralık 2026): önceki sürüm ve web derlemesi saklanır. Yeni kod önce
# yedek portta (servislere dokunmadan) sağlık kontrolünden geçer; geçmezse ya da
# yeniden başlatmadan sonra sağlık bozulursa önceki sürüme otomatik dönülür.
PREV_SHA="$(git rev-parse HEAD)"
WEB_DIST="apps/web/.next-prod"
WEB_PREV="apps/web/.next-prod.prev"
CANARY_PORT="${DEPLOY_CANARY_PORT:-9100}"

# /system/health: paper_safe ve no_execution true olmalı (Iron Law 1).
healthy() {  # healthy PORT
  curl -fsS --max-time 20 "http://127.0.0.1:$1/api/v1/system/health" \
    | .venv/bin/python -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if d.get("paper_safe") is True and d.get("no_execution") is True else 1)'
}

rollback() {  # rollback REASON — kodu ve web derlemesini önceki sürüme döndür
  echo "deploy: GERI DONUS ($1) -> ${PREV_SHA:0:7}" >&2
  git reset --hard "$PREV_SHA"
  .venv/bin/pip install -e . >/dev/null
  if [ -d "$WEB_PREV" ]; then
    rm -rf "$WEB_DIST"
    cp -a "$WEB_PREV" "$WEB_DIST"
  fi
}

echo "deploy: fetch origin/${BRANCH}"
git fetch origin "$BRANCH"
git checkout "$BRANCH"
git reset --hard "origin/${BRANCH}"

if [ ! -d ".venv" ]; then
  python3 -m venv .venv
fi

echo "deploy: python deps"
. .venv/bin/activate
pip install --upgrade pip
pip install -e .

# Next 15 en az Node 18.18 ister. Eskiyse paketlere ve derlemeye dokunmadan dur:
# calisan web eski node_modules ve .next-prod ile hizmete devam eder.
if ! node -e 'const [a,b]=process.versions.node.split(".").map(Number);process.exit(a>18||(a===18&&b>=18)?0:1)'; then
  echo "deploy: Node $(node -v) < 18.18 (Next 15) - web atlandi; EC2'de Node'u yukselt" >&2
  exit 1
fi

# Ön kontrol (kanarya): yeni kodla yalnız API (tick ve öğrenme yok) yedek portta
# açılır; sağlıklı değilse çalışan servislere hiç dokunmadan önceki sürüme dönülür.
echo "deploy: on kontrol (port ${CANARY_PORT})"
.venv/bin/python -m uvicorn apps.api.main:app --host 127.0.0.1 --port "$CANARY_PORT" \
  >/tmp/eyay-canary.log 2>&1 &
CANARY_PID=$!
canary_ok=1
for _ in $(seq 1 45); do
  if healthy "$CANARY_PORT" >/dev/null 2>&1; then canary_ok=0; break; fi
  sleep 2
done
kill "$CANARY_PID" 2>/dev/null || true
wait "$CANARY_PID" 2>/dev/null || true
if [ "$canary_ok" -ne 0 ]; then
  tail -n 40 /tmp/eyay-canary.log >&2 || true
  rollback "on kontrol saglik vermedi"
  exit 1
fi
echo "deploy: on kontrol ok"

echo "deploy: web deps"
pnpm install --filter web --frozen-lockfile

echo "deploy: web build"
if [ -d "$WEB_DIST" ]; then
  rm -rf "$WEB_PREV"
  cp -a "$WEB_DIST" "$WEB_PREV"
fi
if ! (cd apps/web && NEXT_DIST_DIR=.next-prod pnpm build); then
  rollback "web derlemesi basarisiz"
  exit 1
fi

# Öğrenme otonomi flag'leri (Grup B, owner kararı) — PROD .env'de yoksa ekle.
# Bunlar SIR DEĞİL, davranış toggle'ı: ortak env yükleyici API ve worker
# süreçlerinde APP_DIR/.env'i okur. Idempotent (grep -q guard) → deploy'da çoğalmaz;
# owner .env'de değeri elle değiştirirse (örn. =0) korunur (yalnız YOK ise eklenir).
# Instance rebuild'de de kalıcı (SSH gerektirmez).
ensure_env() {  # ensure_env KEY VALUE — yalnız YOK ise ekle (owner elle ezerse korunur)
  touch "$APP_DIR/.env"
  grep -q "^$1=" "$APP_DIR/.env" 2>/dev/null || echo "$1=$2" >> "$APP_DIR/.env"
}
set_env() {  # set_env KEY VALUE — replace-or-add (değeri ZORLA ayarla; diğer satırlar korunur)
  touch "$APP_DIR/.env"
  grep -v "^$1=" "$APP_DIR/.env" > "$APP_DIR/.env.tmp" 2>/dev/null || true
  echo "$1=$2" >> "$APP_DIR/.env.tmp"
  mv "$APP_DIR/.env.tmp" "$APP_DIR/.env"
}
# K-0b aktivasyonu (2026-07-04, owner karari): kesif motoru / sektor rotasyonu
# AÇIK — salt-gozlem (karar zinciri/RiskGate/tik'e sifir temas), sektor karnesi
# birikmeye baslar. Lokal .env'de de =1 (owner kurali: lokal+AWS senkron).
ensure_env DISCOVERY_SCAN_ENABLED 1
# B serisi backtest-challenger (2026-07-05, owner karari): izole/shadow gecmis-
# yeniden-kurma verisi otomatik biriksin. Canli agirlik/paper/karara temas ETMEZ
# (yalniz backtest_challenger dosyalari); B-2 uretim (gunluk interval) + B-3 karne
# + B-4 terfi degerlendirmesi. Lokal .env'de de =1 (owner kurali: lokal+AWS senkron).
set_env BACKTEST_CHALLENGER_ENABLED 0
# Public, read-only crypto OHLCV fallback. CoinGecko remains secondary;
# this prevents a rate-limit from making technical cells use old disk bars.
ensure_env EYAY_KRAKEN_OHLCV_ENABLED true
# Binance spot gercek mumlari (owner karari 2026-10-30): kripto barlarinin
# CoinGecko aylik kotasina bagimliligini kaldirir. Salt okuma; lokal .env=true.
ensure_env EYAY_BINANCE_OHLCV_ENABLED true
# D5 sinyal karnesi (2026-07-06, owner "10/10" hedefi): learning worker haftada
# bir 8 sinyal x 4 TF karnesini (v2 sert cetvel) uretir; pano step-14 izler.
# SALT-GOZLEM: canli skora/karara/paper'a ASLA yazmaz; bar arsivi buyudukce
# pencere kendiliginden uzar. Rollback = flag kapat. Lokal .env'de de =1.
ensure_env SUBSIGNAL_SCORECARD_ENABLED 1
# Kanonik canli karar yolu (2026-10-30): eksik veri modulu notr 50 sayilir ve
# hucre notre zorlanir (missing_module_policy: fixed). Lokal .env'de =1; AWS'te
# deploy betigi yazmadigi icin eski yolda kaliyordu (owner kurali: lokal+AWS
# senkron).
ensure_env E_YAY_CANONICAL_RUNTIME 1
# YZ anlatici modelleri (owner karari 2026-10-30): OpenRouter ucretsiz katmanda
# (bakiye 0) ucretli model cagrilamaz -> ucretsiz model; Groq fiilen kullanilan
# modele sabitlenir. Yalniz anlatim; karar zincirine girmez. Lokal .env ile ayni.
set_env OPENROUTER_MODEL google/gemma-4-31b-it:free
set_env GROQ_MODEL openai/gpt-oss-120b
# T2 (2026-07 dis denetim P0-4) — API yazma-istekleri kilidi. Token SIR'dir:
# degeri git'te DEGIL, GitHub Actions secret'inda yasar (deploy-ec2.yml env ile
# gecirir). Secret tanimli degilse dokunulmaz -> kilit kapali kalir (bayt-ayni).
# set_env: secret rotasyonunda kutudaki degeri de zorla gunceller.
if [ -n "${API_AUTH_TOKEN:-}" ]; then
  set_env API_AUTH_TOKEN "$API_AUTH_TOKEN"
fi
# Benzinga haber API anahtari (owner karari 2026-11-13) — SIR: GitHub Actions
# secret'inda yasar, deploy-ec2.yml env ile gecirir. Secret yoksa dokunulmaz ->
# saglayici kapali kalir. Deger log'a yazilmaz.
if [ -n "${BENZINGA_API_KEY:-}" ]; then
  set_env BENZINGA_API_KEY "$BENZINGA_API_KEY"
  echo "deploy: BENZINGA_API_KEY .env'e yazildi (deger gosterilmez)"
fi
# Yedek fiyat zinciri (TwelveData, AlphaVantage, Finnhub; owner karari 2026-11-23)
# — SIR: GitHub Actions secret'inda yasar. Secret yoksa dokunulmaz -> o yedek
# kaynak kapali kalir. Degerler log'a yazilmaz.
if [ -n "${TWELVEDATA_API_KEY:-}" ]; then
  set_env TWELVEDATA_API_KEY "$TWELVEDATA_API_KEY"
  echo "deploy: TWELVEDATA_API_KEY .env'e yazildi (deger gosterilmez)"
fi
if [ -n "${ALPHAVANTAGE_API_KEY:-}" ]; then
  set_env ALPHAVANTAGE_API_KEY "$ALPHAVANTAGE_API_KEY"
  echo "deploy: ALPHAVANTAGE_API_KEY .env'e yazildi (deger gosterilmez)"
fi
if [ -n "${FINNHUB_API_KEY:-}" ]; then
  set_env FINNHUB_API_KEY "$FINNHUB_API_KEY"
  echo "deploy: FINNHUB_API_KEY .env'e yazildi (deger gosterilmez)"
fi
# Resmi makro kaynak anahtarlari (FRED, EIA, BLS; owner karari 2026-11-25) — SIR:
# GitHub Actions secret'inda yasar. Secret yoksa dokunulmaz. Degerler log'a yazilmaz.
if [ -n "${FRED_API_KEY:-}" ]; then
  set_env FRED_API_KEY "$FRED_API_KEY"
  echo "deploy: FRED_API_KEY .env'e yazildi (deger gosterilmez)"
fi
if [ -n "${EIA_API_KEY:-}" ]; then
  set_env EIA_API_KEY "$EIA_API_KEY"
  echo "deploy: EIA_API_KEY .env'e yazildi (deger gosterilmez)"
fi
if [ -n "${BLS_API_KEY:-}" ]; then
  set_env BLS_API_KEY "$BLS_API_KEY"
  echo "deploy: BLS_API_KEY .env'e yazildi (deger gosterilmez)"
fi

# Grup 7 olcumu (26 Kasim 2026, gecici): donmus ogrenilen tablolarin AWS ozeti, salt
# okuma. Iki ortami tek tablo setinde birlestirme karari (owner) verilince kalkar.
.venv/bin/python - data/runtime <<'PY' || true
import json, pathlib, sys
rt = pathlib.Path(sys.argv[1])
def load(name):
    try:
        return json.loads((rt / name).read_text(encoding="utf-8"))
    except Exception as exc:
        return {"_error": type(exc).__name__}
t = load("tf_targets.json")
print("G7 tf_targets.current", json.dumps(t.get("current"), sort_keys=True))
for name in ("platt.json", "calibration.json"):  # varsayilan yol platt.json; yerel .env calibration.json
    c = load(name)
    print("G7 calibration", name, json.dumps({"global": [c.get("a"), c.get("b"), c.get("samples"), c.get("status"), c.get("fitted_at")], **{k: [v.get("a"), v.get("b"), v.get("samples"), v.get("status")] for k, v in (c.get("per_timeframe") or {}).items()}}, sort_keys=True))
p = load("empirical_pwin.json")
print("G7 empirical_pwin", json.dumps({k: [v.get("n"), v.get("p_win"), v.get("avg_win_r"), v.get("avg_loss_r")] for k, v in (p.get("cells") or {}).items()}, sort_keys=True))
b = load("regime_risk_brake.json")
print("G7 regime_brake", json.dumps({k: [v.get("braked"), (v.get("evidence") or {}).get("live")] for k, v in (b.get("per_regime") or {}).items()}, sort_keys=True))
PY

echo "deploy: restart services"
sudo systemctl restart eyay-supervisor.service
sudo systemctl restart eyay-web.service

# Health-check retry: t3.small'da API/web port'a bind olması 6sn'den uzun
# sürebiliyor (ağır import + state yükleme). Tek-seferlik curl yanlış-negatif
# veriyordu (kod aslında canlıya çıkmış olsa bile deploy "failed" görünüyordu).
# Başarı için ~60sn grace; gerçek crash'te (servis active değil / port hiç
# açılmıyor) yine non-zero exit ile patlar.
wait_for() {
  local what="$1" tries="${3:-30}" i
  for ((i = 1; i <= tries; i++)); do
    if eval "$2" >/dev/null 2>&1; then
      echo "deploy: $what ok (${i}. denemede)"
      return 0
    fi
    sleep 2
  done
  echo "deploy: $what FAILED ($((tries * 2))sn sonra hâlâ cevap yok)" >&2
  return 1
}

# Yeniden başlatma sonrası sağlık: servisler aktif, API paper_safe/no_execution, web
# cevap veriyor. Biri tutmazsa önceki sürüme dönülür ve servisler onunla kalkar.
post_ok=0
systemctl is-active --quiet eyay-supervisor.service || post_ok=1
systemctl is-active --quiet eyay-web.service || post_ok=1
[ "$post_ok" -eq 0 ] && { wait_for "api"  "healthy 9000" 30 || post_ok=1; }
[ "$post_ok" -eq 0 ] && { wait_for "web"  "curl -fsSI http://127.0.0.1:3000/" 30 || post_ok=1; }
if [ "$post_ok" -ne 0 ]; then
  rollback "yeniden baslatma sonrasi saglik bozuk"
  sudo systemctl restart eyay-supervisor.service
  sudo systemctl restart eyay-web.service
  wait_for "api (onceki surum)" "healthy 9000" 30 || true
  exit 1
fi

echo "deploy: ok $(git rev-parse --short HEAD)"
