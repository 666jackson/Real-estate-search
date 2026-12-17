#!/usr/bin/env bash
# 審查 Codex 的 UI 修改：只輸出精簡的 PASS／FAIL 結果。
# 用法：scripts/review_ui.sh [基準 commit，預設 HEAD]
set -u
cd "$(dirname "$0")/.."
BASE="${1:-HEAD}"
fail=0
ok()  { printf 'PASS  %s\n' "$1"; }
bad() { printf 'FAIL  %s\n' "$1"; fail=1; }

# 1. 改動範圍：只能在 app/static/
changed=$( { git diff --name-only "$BASE"; git ls-files --others --exclude-standard; } | sort -u )
outside=$(printf '%s\n' "$changed" | grep -v '^$' | grep -v '^app/static/' || true)
n=$(printf '%s\n' "$changed" | grep -c . || true)
if [ -z "$outside" ]; then ok "範圍：$n 個檔案，全在 app/static/"
else bad "範圍：改到 app/static/ 以外 → $(echo $outside)"; fi

# 2. JS 語法（內嵌 <script> 與 app/static 下的 .js）
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
js_err=""
for f in app/static/*.html; do
  [ -f "$f" ] || continue
  python3 - "$f" "$tmp" <<'EOF'
import re,sys,os
s=open(sys.argv[1],encoding='utf-8').read()
for i,b in enumerate(re.findall(r'<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>',s,re.S)):
    open(os.path.join(sys.argv[2],f"{os.path.basename(sys.argv[1])}.{i}.js"),'w').write(b)
EOF
done
for j in "$tmp"/*.js $(find app/static -name '*.js' 2>/dev/null); do
  [ -f "$j" ] || continue
  node --check "$j" >/dev/null 2>"$tmp/err" || js_err="$js_err $(basename "$j"): $(head -c 200 "$tmp/err" | tr '\n' ' ')"
done
[ -z "$js_err" ] && ok "JS 語法" || bad "JS 語法 →$js_err"

# 3. 測試
res=$(.venv/bin/python -m pytest -q tests 2>&1 | tail -1)
echo "$res" | grep -qE 'failed|error' && bad "pytest：$res" || ok "pytest：$res"

# 4. 資料出處與免責聲明仍在
miss=""
for s in 'maps.nlsc.gov.tw' 'plvr.land.moi.gov.tw' 'data.gov.tw/dataset/155472' 'data.gov.tw/dataset/168887' \
         'data.gov.tw/dataset/132391' 'data.gov.tw/dataset/31569' 'data.gov.tw/license' '不代表政府機關立場'; do
  grep -rqF "$s" app/static || miss="$miss $s"
done
[ -z "$miss" ] && ok "資料出處與免責聲明" || bad "缺少出處 →$miss"

# 5. 沒有寫死金鑰
if grep -rnE 'AIza[0-9A-Za-z_-]{20,}|sk-[A-Za-z0-9]{20,}' app/static >/dev/null; then bad "前端出現疑似金鑰"
else ok "無寫死金鑰"; fi

# 6. 街景開啟時隱藏地圖（Google 條款 3.2.3(e)）— 字串檢查，需截圖確認
grep -rqE 'sv-on[^{]*#map[^{]*\{[^}]*visibility:\s*hidden' app/static \
  && ok "街景開啟時隱藏地圖（規則存在）" || bad "找不到街景開啟時隱藏地圖的 CSS 規則"

# 7. 照片與 591
grep -rq 'private_photos' app/static && bad "前端出現 private_photos 路徑" || ok "前端無照片儲存路徑"
grep -rqiE '<(iframe|img)[^>]+591\.com' app/static && bad "內嵌了 591 內容" || ok "591 只有連結"

# 8. 色階
grep -qE 'RAMP' app/static/index.html && ok "色階 RAMP 存在（換色需附 CVD 驗證）" || bad "找不到 RAMP 色階"

# 9. 3D cost / licence guards
if grep -rqE 'createWorldTerrain|IonResource|IonImageryProvider|Ion\.defaultAccessToken *= *["'"'"'][A-Za-z0-9]' app/static; then bad "3D：使用了 Cesium ion（可能需帳號／計費）"
else ok "3D：未使用 Cesium ion"; fi
if grep -rq 'tile.googleapis.com' app/static; then
  grep -rq 'google_3d_enabled' app/static && grep -rqE 'showCreditsOnScreen *: *true' app/static \
    && ok "3D：Google 3D 受 google_3d_enabled 開關控制且顯示出處" || bad "3D：Google 3D 未受開關控制或未設 showCreditsOnScreen:true"
else ok "3D：未直接呼叫 Google 3D Tiles"; fi
if grep -rq '3dtiles.nlsc.gov.tw' app/static; then
  grep -rq '三維建物' app/static && ok "3D：國土測繪中心三維建物出處存在" || bad "3D：缺少「三維建物：內政部國土測繪中心」出處"
fi

# 10. background media attribution (photos CC BY/BY-SA, videos Pexels/Pixabay credited)
for f in bg/credits.json video/credits.json; do
  [ -f app/static/$f ] || continue
  grep -rqF "$f" app/static --include=*.html --include=*.js \
    && ok "背景影像：$f 作者／授權有載入" || bad "背景影像：未顯示 $f 的作者與授權"
done
# 11. font licences shipped with fonts
for f in app/static/fonts/*.woff2; do :; done
ls app/static/fonts/OFL*.txt >/dev/null 2>&1 && ok "字型：OFL 授權檔存在" || bad "字型：缺少 OFL 授權檔"

echo "----"
git diff --stat "$BASE" -- app/static | tail -1
[ $fail -eq 0 ] && echo "結果：全部通過" || echo "結果：有項目未通過"
exit $fail
