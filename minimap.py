"""戰鬥右上角小地圖：找自己的位置（紅白箭頭）、邊走邊記住地形，走路時避開牆壁／水／懸崖。

做法（只看截圖，不讀遊戲資料、不連網路）：
  1. 用藍色標題列找到小地圖的位置
  2. 小地圖上「紅色外框、白色中心」的箭頭 = 自己（磁鐵也是紅白色，但白色在邊上）
  3. 自己走過的地方一定能走 → 記下那些地方的顏色；顏色差很多的（牆、水、樹、黑色空地）當作障礙
  4. 往某個方向走之前，先在小地圖上看前面有沒有障礙，有就換一個最接近、又走得通的方向
  5. 每張地圖學到的地形存在 minimap 資料夾，下一場一進來就知道
"""
import heapq
import math
import os
import random
import re
import time

import cv2
import numpy as np

LOOK = 7.0           # 往前檢查幾個小地圖像素（約 10 格地圖）
DEFAULT_SCALE = 20.0  # 還沒量到之前：畫面上幾個像素 ≈ 小地圖 1 個像素
MAGNET_NEAR = 30.0    # 磁鐵在這個距離內（小地圖像素，約 2～3 個畫面）就先去撿
PORTRAIT_R = 0.088    # 圓形大頭照（薩滿圖騰／施法者）的半徑 ÷ 小地圖寬
HUNT_NEAR = 6.0       # 離大頭照這麼近（小地圖像素，約 120 畫面像素）就算到了 → 在旁邊繞著打
HUNT_RING = 3.5       # 繞的時候離它多遠
HUNT_STALL = 10.0     # 這麼多秒都沒有更接近 → 走不過去，先跳過
MM_REF = 209         # 小地圖分析用的大小（舊介面小地圖的寬度；新介面小地圖比較小 → 先放大到這個大小，所有門檻照舊）
HUNT_GIVEUP = 30.0    # 在旁邊打了這麼多秒圖示還在 → 先去別的地方，等一下再回來
SHAMAN_MISS = 8       # 大頭照連續這麼多次（每 0.4 秒看一次 ≈ 3 秒）都沒看到才算不見了（被箭頭、特效擋住一下不算）
SHAMAN_KILL_R = 22.0  # 不見之前幾秒內自己離它這麼近（小地圖像素）→ 算打掉了
SHAMAN_NAME = {"totem": "薩滿圖騰", "caster": "薩滿施法者"}


# ---------------------------------------------------------------------
#  找小地圖、找箭頭
# ---------------------------------------------------------------------
HDR_RATIO = (0.10, 0.21)    # 標題列高度 ÷ 標題列寬度（舊介面 34/216、12/6 版 25/158 ≈ 0.157）


def _row_runs(mask_row, mid):
    if not mask_row[mid]:
        return None
    a = mid
    while a > 0 and mask_row[a - 1]:
        a -= 1
    b = mid
    while b + 1 < len(mask_row) and mask_row[b + 1]:
        b += 1
    return a, b


BTN_X = (0.084, 0.754, 0.914)   # 小地圖下面三顆按鈕（統計、－、＋）的中心，÷ 地圖寬
BTN_Y = 0.926


def _buttons_ok(frame, mx0, my0, mw):
    """驗證：地圖下面要有那三顆按鈕（白底或深藍底的小方塊）→ 範圍沒抓錯"""
    H, W = frame.shape[:2]
    r = max(3, int(mw * 0.045))
    good = 0
    for rx in BTN_X:
        best = 0.0
        for dy in (-0.04, -0.02, 0.0, 0.02, 0.04):
            cx, cy = int(mx0 + rx * mw), int(my0 + (BTN_Y + dy) * mw)
            if cy - r < 0 or cy + r > H or cx - r < 0 or cx + r > W:
                continue
            hsv = cv2.cvtColor(frame[cy - r:cy + r, cx - r:cx + r], cv2.COLOR_BGR2HSV)
            h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
            white = (s <= 60) & (v >= 190)
            navy = (h >= 100) & (h <= 126) & (s >= 70) & (v >= 45) & (v <= 150)
            best = max(best, float(white.mean()), float(navy.mean()))
        good += best >= 0.55
    return good >= 2


def find_panel(frame):
    """右上角小地圖。回傳 ((地圖區 x, y, w, h), (標題列 x, y, w, h)) 或 None
    標題列是藍色、上下漸層、左邊有地圖名稱和座標的字。介面改過好幾次：
    - 舊介面／12/7 之後：淺藍色標題列，地圖約 209 像素
    - 12/6 那一版：深藍色標題列、下面一條金線，地圖約 151 像素
    以前是找「顏色均勻的藍色列」，但地圖上方剛好是深藍色的海（哥布靈營地）時，海也會被當成標題列
    → 小地圖範圍抓錯、大小一直變（薩滿大頭照因此認不出來）。
    現在：只用標題列最上面那幾列（海的顏色比標題列飽和很多，不算）量出寬度，
    標題列的底在右邊沒有字的地方找，最後確認地圖下面有那三顆按鈕。"""
    H, W = frame.shape[:2]
    x0, y1 = int(W * 0.66), int(H * 0.30)
    sub = frame[:y1, x0:]
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    hh, ss, vv = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    blue = (hh >= 100) & (hh <= 126) & (ss >= 50) & (vv >= 60)
    b0, b1 = int(W * 0.86) - x0, int(W * 0.96) - x0
    if b1 - b0 < 10:
        return None
    v = vv[:, b0:b1].astype(np.float32)
    bm = blue[:, b0:b1]
    frac = bm.mean(axis=1)
    std = np.array([v[y][bm[y]].std() if bm[y].sum() > 5 else 99.0 for y in range(len(v))])
    sat = np.array([np.median(ss[y, b0:b1][bm[y]]) if bm[y].sum() > 5 else 255 for y in range(len(v))])
    # 標題列最上面幾列：顏色均勻（還沒到字）。地圖上方如果是深藍色的海，海也很均勻 → 海的顏色比標題列飽和很多（S 170 以上）
    clean = np.nonzero((frac >= 0.9) & (std <= 5.0) & (sat <= 165))[0]
    if len(clean) < 3:
        return None
    run = [int(clean[0])]
    for y in clean[1:]:
        if y - run[-1] <= 2:
            run.append(int(y))
        else:
            break
    if len(run) < 3 or run[0] > H * 0.2:
        return None
    mid = (b0 + b1) // 2
    # 標題列的寬度（上面是圓角 → 用這段最寬的一列）
    # 寬度：這幾列最常見的寬度（上面圓角的列比較窄；旁邊剛好是藍色背景〔晚上的天空〕的列會比較寬）
    rr = [r for r in (_row_runs(blue[y], mid) for y in run) if r]
    if not rr:
        return None
    xa, xb = max(rr, key=lambda r: (sum(1 for q in rr if abs(q[0] - r[0]) <= 1 and abs(q[1] - r[1]) <= 1), r[1] - r[0]))
    w = xb - xa + 1
    if not (W * 0.10 <= w <= W * 0.28) or x0 + xb < W * 0.93:
        return None
    ya = run[0]
    # 標題列的底：在右邊沒有字的地方，由上往下找顏色突然變很多的那一列（下面是金線／地圖）
    ca, cb = max(xa, xb - int(w * 0.2)), xb - int(w * 0.05)
    lo, hi = ya + int(w * HDR_RATIO[0]), min(sub.shape[0] - 1, ya + int(w * HDR_RATIO[1]) + 2)
    med = np.median(sub[:, ca:cb].astype(np.int32), axis=1)
    yb = None
    for y in range(lo, hi + 1):
        if np.abs(med[y] - med[y - 1]).sum() > 60 or not blue[y, ca:cb].mean() >= 0.5:
            yb = y - 1
            break
    if yb is None:
        return None
    # 寬度用標題列底部再量一次（沒有圓角、沒有字）：每一列各量、取最常見的
    rb_ = [r for r in (_row_runs(blue[y], mid) for y in range(max(ya + 1, yb - 4), yb)) if r]
    if rb_:
        r = max(rb_, key=lambda r: (sum(1 for q in rb_ if abs(q[0] - r[0]) <= 1 and abs(q[1] - r[1]) <= 1),
                                    r[1] - r[0]))
        if abs((r[1] - r[0]) - (xb - xa)) <= 12:
            xa, xb = r
    mx0, mx1 = x0 + xa + 3, x0 + xb - 3
    my0 = yb + 1
    mid_x = x0 + (xa + xb) // 2
    for _ in range(4):
        if my0 >= H:
            break
        px = frame[my0, mid_x - 10:mid_x + 10].astype(np.int32)
        if px.max(axis=1).mean() >= 200 or px.max(axis=1).mean() <= 35:
            my0 += 1
        else:
            break
    my1 = min(H, my0 + (mx1 - mx0))
    if my1 - my0 < 40 or not _buttons_ok(frame, mx0, my0, mx1 - mx0):
        return None
    return (int(mx0), int(my0), int(mx1 - mx0), int(my1 - my0)), (int(x0 + xa), int(ya), int(xb - xa + 1), int(yb - ya + 1))


def _shift(m, dy, dx):
    """把圖往 (dy, dx) 平移，空出來的地方補 0／False（布林圖、彩色圖都可以）"""
    out = np.zeros_like(m)
    H, W = m.shape[:2]
    if abs(dy) >= H or abs(dx) >= W:
        return out
    ys, yd = (slice(0, H - dy), slice(dy, H)) if dy >= 0 else (slice(-dy, H), slice(0, H + dy))
    xs, xd = (slice(0, W - dx), slice(dx, W)) if dx >= 0 else (slice(-dx, W), slice(0, W + dx))
    out[yd, xd] = m[ys, xs]
    return out


SCROLL_MAX = 40       # 小地圖最多一次捲動幾個像素（再多就是看錯了）
SCROLL_MIN = 0.75     # 累積捲動超過這麼多像素才移（小於一個像素的抖動不算）


def scroll_shift(prev, cur):
    """比較兩張小地圖（灰階）：地圖內容往哪裡移了幾個像素 (dx, dy)（可以有小數）。量不準回傳 None。
    比較大的地圖（例如哥布靈營地）小地圖會跟著角色左右捲動，記住的東西（目標、走不到的地方）要跟著移"""
    H, W = cur.shape[:2]
    h = int(H * 0.8)                         # 下面的按鈕不會跟著捲 → 不看
    a, b = prev[:h].astype(np.float32), cur[:h].astype(np.float32)
    win = cv2.createHanningWindow((W, h), cv2.CV_32F)
    (dx, dy), resp = cv2.phaseCorrelate(a, b, win)
    if resp < 0.2 or abs(dx) > SCROLL_MAX or abs(dy) > SCROLL_MAX:
        return None
    ix, iy = int(round(dx)), int(round(dy))
    if max(abs(ix), abs(iy)) >= 3:
        # 移比較多的時候確認一下：照這個量移過去以後，兩張圖真的比較像（不像就不算）
        ys0, ys1 = max(0, iy), min(h, h + iy)
        xs0, xs1 = max(0, ix), min(W, W + ix)
        if ys1 - ys0 < h // 2 or xs1 - xs0 < W // 2:
            return None
        d1 = float(np.abs(b[ys0:ys1, xs0:xs1] - a[ys0 - iy:ys1 - iy, xs0 - ix:xs1 - ix]).mean())
        d0 = float(np.abs(b[ys0:ys1, xs0:xs1] - a[ys0:ys1, xs0:xs1]).mean())
        if d1 > d0 * 0.7:
            return None
    return float(dx), float(dy)


def _masks(mm):
    hsv = cv2.cvtColor(mm, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    red = ((h < 10) | (h > 170)) & (s > 110) & (v > 110)
    white = (s < 70) & (v > 205)
    gold = (h >= 14) & (h <= 34) & (s >= 150) & (v >= 170)
    return red, white, gold


def find_arrow(mm, red=None, white=None):
    """小地圖上自己的箭頭：紅色外框包住白色中心。回傳 [(x, y, 分數), ...]"""
    if red is None:
        red, white, _ = _masks(mm)
    sides = np.zeros(red.shape, np.int32)
    for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        hit = np.zeros_like(red)
        for k in (1, 2, 3):
            hit |= _shift(red, dy * k, dx * k)
        sides += hit
    enc = white & (sides >= 3)            # 白點四周至少三邊有紅色
    n, _lab, st, _ = cv2.connectedComponentsWithStats(red.astype(np.uint8))
    out = []
    for i in range(1, n):
        x, y, w, hh, a = st[i]
        if a < 20 or w > 34 or hh > 34 or w < 6 or hh < 6:
            continue
        x0, y0, x1, y1 = max(0, x - 3), max(0, y - 3), x + w + 3, y + hh + 3
        e = enc[y0:y1, x0:x1]
        ne = int(e.sum())
        if ne >= 5:
            ys, xs = np.nonzero(e)
            px, py = x0 + float(xs.mean()), y0 + float(ys.mean())
            dup = next((k for k, o in enumerate(out) if math.hypot(o[0] - px, o[1] - py) < 6), None)
            if dup is None:
                out.append((px, py, ne))
            elif ne > out[dup][2]:
                out[dup] = (px, py, ne)
    return out


def _bins(img):
    q = (img >> 4).astype(np.int32)
    return (q[..., 0] << 8) | (q[..., 1] << 4) | q[..., 2]


# 每個色階（16×16×16）的代表色
_BIN_BGR = (np.indices((16, 16, 16)).reshape(3, -1).T * 16 + 8).astype(np.uint8)
_BIN_HSV = cv2.cvtColor(_BIN_BGR.reshape(-1, 1, 3), cv2.COLOR_BGR2HSV).reshape(-1, 3).astype(np.int32)
# 一看就知道不能走的顏色：接近全黑（地圖外、懸崖）、藍色（水、藍綠色的牆）
_PRIOR = (_BIN_HSV[:, 2] < 38) | ((_BIN_HSV[:, 0] >= 88) & (_BIN_HSV[:, 0] <= 128)
                                  & (_BIN_HSV[:, 1] >= 70) & (_BIN_HSV[:, 2] >= 50))


def find_portraits(mm):
    """小地圖上的圓形大頭照：白底、淡紫色外框，裡面是圖騰（深色石像）或施法者（拿法杖的人）。
    加強選項「薩滿圖騰／薩滿施法者」出現時遊戲會提示「找到並擊倒它」，位置就是用這個標的。
    大頭照的大小照理說固定（小地圖寬的 0.088），介面改版、小地圖放大縮小時可能不一樣 → 標準大小找不到再試大一點、小一點的。
    回傳 [(x, y, 半徑, 種類), ...]，種類 = "totem"（圖騰）或 "caster"（施法者）"""
    H, W = mm.shape[:2]
    hsv = cv2.cvtColor(mm, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    lav = ((h >= 120) & (h <= 152) & (s >= 22) & (s <= 140) & (v >= 130)).astype(np.uint8)
    ys, xs = np.nonzero(lav)
    if len(xs) < 40 or len(xs) > 0.2 * H * W:      # 太少 = 沒有；太多 = 這張地圖的地板本身就是這個顏色，分不出來
        return []
    white = ((s < 40) & (v > 215)).astype(np.uint8)
    for k in PORTRAIT_SCALES:
        out = _portraits_at(W * PORTRAIT_R * k, lav, white, xs, ys)
        if out:
            return out
    return []


PORTRAIT_SCALES = (1.0, 1.3, 0.8, 1.6)


def _portraits_at(r0, lav, white, xs, ys):
    H, W = lav.shape
    if r0 < 6:
        return []
    # 外框上的每一點都投票給「離它一個半徑」的位置 → 票最多的地方是圓心
    acc = np.zeros((H, W), np.float32)
    for rr in (r0 - 1.0, r0 + 1.0):
        for a in np.linspace(0, 2 * math.pi, 24, endpoint=False):
            cx = np.round(xs + rr * math.cos(a)).astype(np.int32)
            cy = np.round(ys + rr * math.sin(a)).astype(np.int32)
            ok = (cx >= 0) & (cx < W) & (cy >= 0) & (cy < H)
            acc += np.bincount(cy[ok] * W + cx[ok], minlength=H * W).reshape(H, W)
    acc = cv2.GaussianBlur(acc, (5, 5), 0)
    yy, xx = np.ogrid[:H, :W]
    ang = np.linspace(0, 2 * math.pi, 48, endpoint=False)
    dr = max(1.0, r0 * 0.054)        # 外框的粗細跟著大小
    out = []
    for _ in range(6):
        _mn, _mx, _l, (x, y) = cv2.minMaxLoc(acc)
        hit = 0
        for a in ang:       # 驗證：外框一圈有多少是淡紫色
            for rr in (r0 - 2.5 * dr, r0 - 1.5 * dr, r0 - 0.5 * dr, r0 + 0.5 * dr, r0 + 1.5 * dr):
                px, py = int(round(x + rr * math.cos(a))), int(round(y + rr * math.sin(a)))
                if 0 <= px < W and 0 <= py < H and lav[py, px]:
                    hit += 1
                    break
        ring = hit / float(len(ang))
        inner = (xx - x) ** 2 + (yy - y) ** 2 <= (r0 - 3 * dr) ** 2
        wf = float(white[inner].mean()) if inner.any() else 0.0
        if ring >= 0.62 and wf >= 0.15:
            out.append((float(x), float(y), float(r0), "caster" if wf >= 0.36 else "totem"))
        elif ring < 0.45:
            break
        cv2.circle(acc, (x, y), int(r0 * 0.9), 0, -1)
    return out


def _maxf3(a):
    """16×16×16 色階表：每個色階取旁邊一格的最大值（材質有點雜，顏色差一點點也算同一種）"""
    out = a.reshape(16, 16, 16).copy()
    for ax in range(3):
        b = out.copy()
        sa, sb = [slice(None)] * 3, [slice(None)] * 3
        sa[ax], sb[ax] = slice(1, None), slice(None, -1)
        b[tuple(sa)] = np.maximum(b[tuple(sa)], out[tuple(sb)])
        b[tuple(sb)] = np.maximum(b[tuple(sb)], out[tuple(sa)])
        out = b
    return out.reshape(-1)


def astar(obst, start, goal, max_nodes=12000):
    """格子地圖上 8 方向的 A*；obst[y, x] = True 不能走。回傳 [(x, y), ...] 或 None"""
    H, W = obst.shape
    sx, sy = start
    gx, gy = goal
    if not (0 <= sx < W and 0 <= sy < H and 0 <= gx < W and 0 <= gy < H):
        return None
    openq = [(0.0, (sx, sy))]
    came = {(sx, sy): None}
    g = {(sx, sy): 0.0}
    n = 0
    while openq and n < max_nodes:
        n += 1
        _, cur = heapq.heappop(openq)
        if abs(cur[0] - gx) <= 1 and abs(cur[1] - gy) <= 1:
            path = []
            while cur:
                path.append(cur)
                cur = came[cur]
            return path[::-1]
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                if not dx and not dy:
                    continue
                nx, ny = cur[0] + dx, cur[1] + dy
                if not (0 <= nx < W and 0 <= ny < H) or obst[ny, nx]:
                    continue
                if dx and dy and (obst[cur[1], nx] or obst[ny, cur[0]]):
                    continue           # 不要從斜角縫鑽過去
                ng = g[cur] + (1.414 if dx and dy else 1.0)
                if ng < g.get((nx, ny), 1e18):
                    g[(nx, ny)] = ng
                    came[(nx, ny)] = cur
                    heapq.heappush(openq, (ng + math.hypot(gx - nx, gy - ny), (nx, ny)))
    return None


# ---------------------------------------------------------------------
#  被牆圍起來的場地（例如「哥布靈王座」：整場都在一個四方形的圍牆裡面打）
# ---------------------------------------------------------------------
def _runs(line, lo):
    """一排 0/1 → 連續是 1、長度至少 lo 的區段 [(開始, 結束)]"""
    d = np.diff(np.concatenate(([0], line.astype(np.int8), [0])))
    st, en = np.nonzero(d == 1)[0], np.nonzero(d == -1)[0]
    return [(int(a), int(b)) for a, b in zip(st, en) if b - a >= lo]


def wall_mask(bg, seen, pos):
    """小地圖上「像牆」的顏色：比自己附近的地板暗很多，或是灰灰的（石牆）、又比地板暗一點"""
    H, W = seen.shape
    hsv = cv2.cvtColor(cv2.blur(bg, (3, 3)), cv2.COLOR_BGR2HSV)
    sat, v = hsv[..., 1].astype(np.float32), hsv[..., 2].astype(np.float32)
    px, py = pos
    R = int(0.22 * W)
    ya, yb, xa, xb = max(0, int(py) - R), min(H, int(py) + R), max(0, int(px) - R), min(W, int(px) + R)
    sub = seen[ya:yb, xa:xb]
    if sub.size == 0 or sub.sum() < 0.4 * sub.size:
        return None
    floor = float(np.median(v[ya:yb, xa:xb][sub]))
    return (((v < 0.70 * floor) | ((sat < 75) & (v < 0.95 * floor))) & seen).astype(np.uint8)


def _wall_bands(dark, unk, lo, thick, p_other, R):
    """找橫的牆：每一列裡夠長、大部分是牆色的區段；連續幾列算同一道牆（太厚的是一大片暗色，不是牆）。
    回傳 [(第一列, 最後一列, 左端, 右端)]"""
    rows = {}
    for y in range(dark.shape[0]):
        for a, b in _runs(unk[y], lo):
            if dark[y, a:b].mean() < 0.6 or a > p_other + R or b < p_other - R:
                continue
            if y not in rows or b - a > rows[y][1] - rows[y][0]:
                rows[y] = (a, b)
    out, ys, i = [], sorted(rows), 0
    while i < len(ys):
        j = i
        while j + 1 < len(ys) and ys[j + 1] == ys[j] + 1:
            j += 1
        if j - i + 1 <= thick:
            out.append((ys[i], ys[j], min(rows[y][0] for y in ys[i:j + 1]), max(rows[y][1] for y in ys[i:j + 1])))
        i = j + 1
    return out


def find_arena(bg, seen, pos, gap=9, thick=11):
    """自己是不是站在一圈四方形的圍牆裡面。是 → 回傳圍牆裡面能走的範圍 (x0, y0, x1, y1)（小地圖像素）。
    條件很嚴：上下左右四道細細的牆、而且要接成一圈；一般的地圖（山洞、城鎮、野外）不會符合。"""
    if bg is None or seen is None or pos is None:
        return None
    H, W = seen.shape
    dark = wall_mask(bg, seen, pos)
    if dark is None:
        return None
    px, py = pos
    lo, R = int(0.18 * W), int(0.12 * W)
    # 圖示（自己的箭頭、寶箱、頭目的紅點）蓋住的地方看不到地形 → 當成「可能是牆」，牆才不會被圖示切斷
    unk = ((dark > 0) | ~seen).astype(np.uint8)
    hz = cv2.morphologyEx(unk, cv2.MORPH_CLOSE, np.ones((1, gap), np.uint8)) > 0
    vt = cv2.morphologyEx(unk, cv2.MORPH_CLOSE, np.ones((gap, 1), np.uint8)) > 0
    hb = _wall_bands(dark, hz, lo, thick, px, R)
    vb = _wall_bands(dark.T, vt.T, lo, thick, py, R)

    def pairs(bs, p, size):
        out = []
        for i, a in enumerate(bs):
            for b in bs[i + 1:]:
                lo_, hi_ = a[1] + 1, b[0] - 1          # 兩道牆中間能走的範圍
                if 0.15 * size <= hi_ - lo_ <= 0.7 * size and lo_ - 3 <= p <= hi_ + 3:
                    out.append((lo_, hi_, a, b))
        return out
    best = None
    for y0, y1, t, b in pairs(hb, py, H):
        for x0, x1, l, r in pairs(vb, px, W):
            # 四道牆要接成一圈
            if any(s_[2] > x0 + 3 or s_[3] < x1 - 3 for s_ in (t, b)) or \
                    any(s_[2] > y0 + 3 or s_[3] < y1 - 3 for s_ in (l, r)):
                continue
            if best is None or (x1 - x0) * (y1 - y0) < (best[2] - best[0]) * (best[3] - best[1]):
                best = (int(x0), int(y0), int(x1), int(y1))
    return best


_DIRS8 = [(math.cos(a), math.sin(a)) for a in [i * math.pi / 4 for i in range(8)]]
_DIRS16 = [(math.cos(a), math.sin(a)) for a in [i * math.pi / 8 for i in range(16)]]


def key_dir(d):
    """方向鍵實際按得出來的方向（跟 Mover 一樣：分量超過 0.38 才按）"""
    if d is None:
        return None
    x = (1 if d[0] > 0.38 else -1 if d[0] < -0.38 else 0)
    y = (1 if d[1] > 0.38 else -1 if d[1] < -0.38 else 0)
    if not x and not y:
        return None
    m = math.hypot(x, y)
    return x / m, y / m


def _norm(v):
    m = math.hypot(v[0], v[1])
    return (v[0] / m, v[1] / m) if m > 1e-6 else None


# ---------------------------------------------------------------------
#  小地圖
# ---------------------------------------------------------------------
class MiniMap:
    def __init__(self, base_dir, keys=True, log=print):
        self.dir = os.path.join(base_dir, "minimap")
        self.keys = keys
        self.log = log
        self.panel = None
        self.panel_ref = None     # 標題列平常的顏色（選單蓋住時會變暗 → 不更新）
        self.panel_next = 0
        self.panel_fail = 0
        self.panel_cand = None    # 跟現在不一樣的範圍：要連續看到兩次才換
        self.name = None
        self.next_t = 0
        self.disabled = False
        self.err_logged = False
        self.ready_logged = False
        self.arena_on = False     # 這一關要不要找「被牆圍起來的場地」（由主程式依關卡設定）
        self._clear_model()
        self.new_game()

    # ---------- 狀態 ----------
    def _clear_model(self):
        self.bg = None
        self.seen = None
        self.wbins = np.zeros(4096, np.float32)   # 走得過去的顏色（走過的路、地上的掉落物）
        self.obins = np.zeros(4096, np.float32)   # 撞到過的顏色
        self.bumpc = None                          # 每個位置撞到過幾次（跨場記住；小東西像燈籠、木桶小地圖上看不到）
        self.lut = None
        self.cover = None
        self.scale = None
        self.scale_obs = []
        self.loaded_name = None
        self.dirty = False
        self.visit = None
        self.block = None
        self.obst = None
        self.sc_ref = None

    def new_game(self):
        """每一場戰鬥開始：先把上一場學到的存檔，等讀到這場的地圖名稱再載入那張地圖的地形
        （不同關卡的地形不會混在一起）"""
        self.disabled = False           # 上一場出錯關掉的，新的一場再試一次
        self.err_logged = False
        if self.name and self.dirty:
            self.save()
        self._clear_model()
        self.name = None
        self.next_t = 0
        self.pos, self.pos_t = None, 0.0
        self.trail = []
        self.hist = []
        self.visit = None
        self.block = None
        self.obst, self.obst_t = None, 0.0
        self.route_cache = None
        self.steer_last, self.steer_t = None, 0.0
        self.chest_pts, self.magnet_pts = [], []
        self.goal = None            # (x, y, 種類)
        self.goal_path, self.goal_path_t = None, 0.0
        self.goal_arrive_t = None
        self.goal_seen_t = 0.0
        self.goal_best, self.goal_best_t = None, 0.0
        self.goal_call_t = 0.0
        self.banned = []            # (x, y, 到什麼時候) 走不到／撿不到的圖示，先跳過
        self.goal_log_t = 0.0
        self.save_t = time.time() + 90
        self.stats = {"steer": 0, "reroute": 0, "unreach": 0, "goals": 0, "picked": 0,
                      "shaman_seen": 0, "shaman_hunt": 0, "shaman_down": 0, "scroll": 0}
        # 薩滿圖騰／施法者（小地圖上的圓形大頭照）
        self.portraits, self.port_next = [], 0.0
        self.shamans = []           # 記住的薩滿（跨過幾次沒看到、捲到小地圖外面也記得）：{x, y, kind, seen_t, miss, near_t}
        self.sc_ref = None          # 量小地圖捲動用的上一張（灰階）
        self.hunt = None            # 正要去打的那一個（self.shamans 裡的一個）
        self.hunt_path, self.hunt_path_t = None, 0.0
        self.hunt_ban = []          # (x, y, 到什麼時候) 走不過去／打不掉的，先跳過
        self.arena = None           # 圍牆裡面能走的範圍 (x0, y0, x1, y1)
        self.arena_obs, self.arena_next, self.arena_logged = [], 0.0, False
        # 頭目的王座：場地上緣中間一個不動的小紅點。紅點不見了 = 頭目離開王座、下場追人
        self.throne, self.throne_obs = None, []
        self.throne_miss, self.throne_chk_t = None, 0.0

    def _file(self, name):
        safe = re.sub(r"[^\w一-鿿]+", "_", name).strip("_") or "map"
        w, h = self.panel[0][2], self.panel[0][3]      # 用小地圖「實際」的大小命名：新舊介面學到的地形分開存
        if abs(w - MM_REF) <= 6 and abs(h - MM_REF) <= 6:
            w = h = MM_REF                              # 量的誤差（差 1～2 像素）不算不同大小
        return os.path.join(self.dir, f"{safe}_{w}x{h}.npz")

    def _msize(self):
        """分析用的小地圖大小 (高, 寬)：跟舊介面差很多就放大／縮小到 MM_REF"""
        return (MM_REF, MM_REF)        # 一律換成同一個大小（差 1～2 像素的也是）→ 學到的地形、門檻都一樣

    def set_name(self, name):
        """讀到地圖名稱：換地圖就存舊的、載入新的"""
        if not name or name == self.name or self.panel is None:
            return
        if self.name and self.dirty:
            self.save()
        old_bg, old_seen, old_w, old_o = self.bg, self.seen, self.wbins, self.obins
        old_scale = (self.scale, self.scale_obs)
        old_bump = self.bumpc
        same_size = old_bg is not None and old_bg.shape[:2] == self._msize()
        keep = self.name is None and same_size      # 名稱還沒讀到前學的，算這張地圖的
        self._clear_model()
        self.name = name
        path = self._file(name)
        try:
            if os.path.exists(path):
                z = np.load(path)
                bg, seen = z["bg"], z["seen"]
                if bg.shape[:2] == self._msize() and z["wbins"].shape == (4096,):
                    self.bg, self.seen = bg.copy(), seen.copy()
                    self.wbins = z["wbins"].astype(np.float32)
                    self.obins = z["obins"].astype(np.float32)
                    if "bumpc" in z.files and z["bumpc"].shape == bg.shape[:2]:
                        self.bumpc = z["bumpc"].copy()
                    sc = float(z["scale"][0]) if "scale" in z.files else 0.0
                    if sc > 0:
                        self.scale, self.scale_obs = sc, [sc] * 5
                    self.loaded_name = name
                    self.log(f"小地圖：認得「{name}」的地形（之前學過），走路會避開牆壁")
        except Exception as e:
            self.log(f"小地圖：讀取「{name}」的地形失敗，重新學：{e}")
        if self.loaded_name is None:
            self.log(f"小地圖：第一次來「{name}」，邊走邊記地形（之後就會避開牆壁）")
        if keep:
            if self.bg is None:
                self.bg, self.seen = old_bg, old_seen
            else:
                self.bg[old_seen] = old_bg[old_seen]
                self.seen |= old_seen
            self.wbins += old_w
            self.obins += old_o
            if old_bump is not None and (self.bumpc is None or self.bumpc.shape == old_bump.shape):
                self.bumpc = old_bump if self.bumpc is None else np.maximum(self.bumpc, old_bump)
            self.scale, self.scale_obs = old_scale
        self.lut = None
        self.dirty = True

    def save(self):
        if not self.name or self.bg is None or not self.dirty or self.panel is None:
            return
        try:
            os.makedirs(self.dir, exist_ok=True)
            path = self._file(self.name)
            tmp = path + ".tmp.npz"
            extra = {"bumpc": self.bumpc} if self.bumpc is not None and self.bumpc.shape == self.bg.shape[:2] else {}
            np.savez_compressed(tmp, bg=self.bg, seen=self.seen, wbins=self.wbins, obins=self.obins,
                                scale=np.array([self.scale or 0.0], np.float32), **extra)
            os.replace(tmp, path)
            self.dirty = False
        except Exception as e:
            self.log(f"小地圖地形存檔失敗：{e}")

    # ---------- 每一張畫面 ----------
    def update(self, frame, now, world=None, name=None):
        if self.disabled:
            return
        try:
            self._update(frame, now, world, name)
        except Exception as e:
            if not self.err_logged:
                self.log(f"小地圖分析出錯（這場先不用小地圖）：{e}")
                self.err_logged = True
            self.disabled = True

    def _update(self, frame, now, world, name):
        if now < self.next_t:
            return
        self.next_t = now + 0.12
        if self.panel is None or now >= self.panel_next:
            p = find_panel(frame)
            self.panel_next = now + (5.0 if p else 1.5)
            close = lambda p1, p2: all(abs(a - b) <= 8 for a, b in zip(p1[0], p2[0]))
            if p:
                self.panel_fail = 0
                if self.panel is not None and close(p, self.panel):
                    p = self.panel          # 只差幾個像素（量的誤差）→ 照舊，不重來
                    self.panel_cand = None
                elif self.panel is not None:
                    # 跟現在用的差很多：可能是看錯（特效、傷害數字剛好蓋在小地圖上）→ 再看一次一樣才換
                    if self.panel_cand is None or not close(p, self.panel_cand):
                        self.panel_cand = p
                        self.panel_next = now + 1.5
                        p = self.panel
                    else:
                        self.panel_cand = None
                if self.panel is None or p is not self.panel:
                    if self.panel is not None:
                        self.save()
                        self._clear_model()
                        self.name = None
                    self.panel = p
                tb = p[1]
                self.panel_ref = frame[tb[1] + tb[3] - 4:tb[1] + tb[3] - 1,
                                       tb[0] + tb[2] // 3:tb[0] + 2 * tb[2] // 3].reshape(-1, 3).mean(0)
            else:
                self.panel_fail += 1
                if self.panel_fail >= 4:
                    self.pos = None
                    return
        if self.panel is None:
            return
        (mx, my, mw, mh), tb = self.panel
        H, W = frame.shape[:2]
        if my + mh > H or mx + mw > W:
            self.panel = None
            return
        # 標題列顏色跟平常差很多 = 被選單蓋住、變暗了 → 這張不用
        cur = frame[tb[1] + tb[3] - 4:tb[1] + tb[3] - 1,
                    tb[0] + tb[2] // 3:tb[0] + 2 * tb[2] // 3].reshape(-1, 3).mean(0)
        if self.panel_ref is not None and np.abs(cur - self.panel_ref).max() > 18:
            return
        if name:
            self.set_name(name)
        mm = frame[my:my + mh, mx:mx + mw]
        sz = self._msize()
        if mm.shape[:2] != sz:          # 小地圖大小不一樣（12/6 那一版比較小）→ 放大成舊的大小再分析
            raw = mm
            mm = cv2.resize(mm, (sz[1], sz[0]), interpolation=cv2.INTER_NEAREST)   # 不混色：小圖示的顏色照原樣
            # 大小差很多的介面：寶箱、磁鐵、薩滿大頭照圖示的大小還沒有實際的畫面可以調 → 存幾張不失真的小地圖給開發者看
            n_ = getattr(self, "ui_samples", 0)
            if abs(mw - MM_REF) > 6 and n_ < 20 and now >= getattr(self, "ui_sample_t", 0):
                self.ui_sample_t, self.ui_samples = now + 30.0, n_ + 1
                try:
                    d_ = os.path.join(self.dir, "new_ui_samples")
                    os.makedirs(d_, exist_ok=True)
                    cv2.imwrite(os.path.join(d_, time.strftime("mm_%m%d_%H%M%S.png")), raw)
                except Exception:
                    pass
        # 小地圖捲動了多少（比較大的地圖會跟著角色左右捲，例如哥布靈營地）→ 記住的位置都跟著移
        g_ = cv2.cvtColor(mm, cv2.COLOR_BGR2GRAY)
        if self.sc_ref is None or self.sc_ref.shape != g_.shape:
            self.sc_ref = g_
        else:
            sh_ = scroll_shift(self.sc_ref, g_)
            if sh_ is not None and max(abs(sh_[0]), abs(sh_[1])) >= SCROLL_MIN:
                self._scroll(int(round(sh_[0])), int(round(sh_[1])))
                self.sc_ref = g_
        red, white, gold = _masks(mm)
        if now >= self.port_next:
            self.port_next = now + 0.4
            try:
                self.portraits = find_portraits(mm)
            except Exception:
                self.portraits = []
            self._track_shamans(now)
        self._find_icons(red, gold)
        if self.arena is not None:
            try:
                self._track_throne(red, now)
            except Exception:
                self.throne_miss = None

        # 自己的位置
        cands = find_arrow(mm, red, white)
        pos = None
        if cands:
            if self.pos is not None and now - self.pos_t < 1.5:
                c = min(cands, key=lambda o: math.hypot(o[0] - self.pos[0], o[1] - self.pos[1]))
                if math.hypot(c[0] - self.pos[0], c[1] - self.pos[1]) < 25:
                    pos = (c[0], c[1])
                elif len(cands) == 1 and now - self.pos_t > 0.6:
                    pos = (c[0], c[1])
            else:
                c = max(cands, key=lambda o: o[2])
                pos = (c[0], c[1])
        if pos is not None:
            self.pos, self.pos_t = pos, now

        # 圖示蓋住的地方（自己、寶箱、磁鐵、怪物點）不能拿來記地形
        cover = cv2.dilate((red | white).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
        n, _lab, st, _ = cv2.connectedComponentsWithStats(gold.astype(np.uint8))
        for i in range(1, n):
            x, y, w, h, _a = st[i]
            cover[max(0, y - 4):y + h + 5, max(0, x - 4):x + w + 5] = True
        if self.pos is not None and now - self.pos_t < 1.0:
            cv2.circle(cover.view(np.uint8), (int(self.pos[0]), int(self.pos[1])), 12, 1, -1)
        for x, y, r, _k in self.portraits:      # 大頭照很大一顆，蓋住的地方不能當成地形（裡面的深色石像會被當成牆）
            cv2.circle(cover.view(np.uint8), (int(round(x)), int(round(y))), int(r + 3), 1, -1)

        self.cover = cover
        if self.bg is None or self.bg.shape != mm.shape:
            self.bg = mm.copy()
            self.seen = np.zeros(mm.shape[:2], bool)
        upd = ~cover
        # 跟記住的地形差很多（小地圖被放大縮小、換了地圖）→ 地形重新記
        both = upd & self.seen
        if both.sum() > 2000:
            diff = np.abs(mm.astype(np.int16) - self.bg.astype(np.int16)).sum(axis=2)
            if (diff[both] > 70).mean() > 0.3:
                self.seen[:] = False
                self.lut = None
                self.bumpc = None       # 撞過的位置也是照舊的小地圖記的 → 對不上了，重新記
        self.bg[upd] = mm[upd]
        newly = upd & ~self.seen
        self.seen |= upd
        if newly.any():
            self.dirty = True

        if self.pos is None or now - self.pos_t > 1.0:
            return
        px, py = self.pos
        if self.arena_on and now >= self.arena_next:
            try:
                self._update_arena(now)
            except Exception:           # 找場地出錯不能讓整個小地圖停掉
                self.arena_next = now + 30
        # 走過的路
        if self.visit is None or self.visit.shape != mm.shape[:2] or self.block is None \
                or self.block.shape != mm.shape[:2]:
            self.visit = np.zeros(mm.shape[:2], np.uint8)
            self.block = np.zeros(mm.shape[:2], np.uint8)
        if not self.trail or math.hypot(px - self.trail[-1][1], py - self.trail[-1][2]) >= 1.5:
            self.trail.append([now, px, py, False])
            cv2.circle(self.visit, (int(px), int(py)), 3, 1, -1)
            if len(self.trail) > 600:
                del self.trail[:100]
        # 箭頭離開後，剛剛走過的地方露出來 → 那裡的顏色 = 可以走
        blur = None
        for t in self.trail:
            if t[3] or now - t[0] < 0.6:
                continue
            tx, ty = int(round(t[1])), int(round(t[2]))
            if math.hypot(tx - px, ty - py) < 12:
                continue
            if not (1 <= tx < mm.shape[1] - 1 and 1 <= ty < mm.shape[0] - 1):
                t[3] = True
                continue
            if cover[ty, tx] or not self.seen[ty, tx]:
                if now - t[0] > 20:
                    t[3] = True
                continue
            if blur is None:
                blur = cv2.blur(self.bg, (3, 3))
            self.wbins[_bins(blur[ty:ty + 1, tx:tx + 1])[0, 0]] += 1
            t[3] = True
            self.lut = None
            self.dirty = True
        # 畫面移動量 ÷ 小地圖移動量 = 比例（換算畫面上東西在小地圖的位置用）
        if world is not None:
            self.hist.append((now, px, py, world[0], world[1]))
            while self.hist and now - self.hist[0][0] > 6:
                self.hist.pop(0)
            old = next((h for h in self.hist if now - h[0] >= 1.5), None)
            if old is not None:
                dp = math.hypot(px - old[1], py - old[2])
                dw = math.hypot(world[0] - old[3], world[1] - old[4])
                if dp >= 5 and dw > 40 and 6 <= dw / dp <= 60:     # 不合理的值不算
                    self.scale_obs.append(dw / dp)
                    del self.scale_obs[:-25]
                    if len(self.scale_obs) >= 5:
                        self.scale = float(np.median(self.scale_obs))
                    self.hist = [h for h in self.hist if h[0] > old[0]]

    def _scroll(self, dx, dy):
        """小地圖的內容移了 (dx, dy) 像素：學到的地形、記住的位置（目標、走不到的地方、薩滿）都跟著移"""
        for k in ("bg", "seen", "visit", "block", "bumpc"):
            a = getattr(self, k, None)
            if a is not None:
                setattr(self, k, _shift(a, dy, dx))
        self.obst, self.route_cache = None, None
        if self.pos is not None:
            self.pos = (self.pos[0] + dx, self.pos[1] + dy)
        for t in self.trail:
            t[1] += dx
            t[2] += dy
        self.hist = [(h[0], h[1] + dx, h[2] + dy) + tuple(h[3:]) for h in self.hist]
        if self.goal is not None:
            self.goal = (self.goal[0] + dx, self.goal[1] + dy) + tuple(self.goal[2:])
        self.goal_path = None
        self.banned = [(x + dx, y + dy, u) for x, y, u in self.banned]
        self.hunt_ban = [(x + dx, y + dy, u) for x, y, u in self.hunt_ban]
        self.chest_pts = [(x + dx, y + dy) for x, y in self.chest_pts]
        self.magnet_pts = [(x + dx, y + dy) for x, y in self.magnet_pts]
        self.portraits = [(p[0] + dx, p[1] + dy) + tuple(p[2:]) for p in self.portraits]
        for s in self.shamans:
            s["x"] += dx
            s["y"] += dy
        self.hunt_path, self.hunt_path_t = None, 0.0
        if self.arena is not None:
            x0, y0, x1, y1 = self.arena
            self.arena = (x0 + dx, y0 + dy, x1 + dx, y1 + dy)
        self.arena_obs = [(o[0] + dx, o[1] + dy, o[2] + dx, o[3] + dy) for o in self.arena_obs]
        if self.throne is not None:
            self.throne = (self.throne[0] + dx, self.throne[1] + dy)
        self.throne_obs = [(o[0], o[1] + dx, o[2] + dy) for o in self.throne_obs]
        self.stats["scroll"] += 1

    def _track_shamans(self, now):
        """這次看到的大頭照跟記住的對起來：新的才報「出現了」；在小地圖裡面卻連續幾次都沒看到 → 不見了
        （不見之前自己就在旁邊 → 算打掉了）。捲到小地圖外面的照樣記著"""
        H, W = self.bg.shape[:2] if self.bg is not None else (MM_REF, MM_REF)
        pos = self.pos if self.pos is not None and now - self.pos_t < 1.0 else None
        for p in self.portraits:
            s = min(self.shamans, key=lambda s: math.hypot(s["x"] - p[0], s["y"] - p[1]), default=None)
            if s is not None and math.hypot(s["x"] - p[0], s["y"] - p[1]) < 10 and s.get("seen_t") != now:
                s.update(x=p[0], y=p[1], seen_t=now, miss=0)
            else:
                self.shamans.append({"x": p[0], "y": p[1], "kind": p[3], "seen_t": now, "miss": 0, "near_t": None})
                self.stats["shaman_seen"] += 1
                self.log(f"小地圖：{SHAMAN_NAME[p[3]]}出現了（地圖上有 {len(self.portraits)} 個）")
        m = W * PORTRAIT_R + 2          # 太靠邊的大頭照本來就認不出來
        keep = []
        for s in self.shamans:
            if pos is not None and math.hypot(s["x"] - pos[0], s["y"] - pos[1]) < SHAMAN_KILL_R:
                s["near_t"] = now
            if s["seen_t"] == now:
                keep.append(s)
                continue
            if not (0 <= s["x"] < W and 0 <= s["y"] < H):
                if now - s["seen_t"] < 180:     # 捲到小地圖外面了：還在，只是看不到
                    keep.append(s)
                continue
            s["miss"] += 1
            edge = not (m <= s["x"] < W - m and m <= s["y"] < H - m)    # 在邊邊只露出一半，本來就不一定認得出來
            if s["miss"] < SHAMAN_MISS * (3 if edge else 1):
                keep.append(s)
                continue
            if s["near_t"] is not None and now - s["near_t"] < 8:
                self.stats["shaman_down"] += 1
                self.log(f"小地圖：{SHAMAN_NAME[s['kind']]}的圖示消失了（打掉了，這局第 {self.stats['shaman_down']} 個）")
        self.shamans = keep
        if self.hunt is not None and not any(s is self.hunt for s in keep):
            self.hunt, self.hunt_path = None, None

    # ---------- 被牆圍起來的場地 ----------
    def _update_arena(self, now):
        """每秒看一次自己是不是在一圈圍牆裡面；連續幾次量到差不多的範圍才算數（取最保守的）"""
        self.arena_next = now + (1.0 if self.arena is None else 4.0)
        box = find_arena(self.bg, self.seen, self.pos)
        if box is None:
            return
        self.arena_obs.append(box)
        del self.arena_obs[:-9]
        if len(self.arena_obs) < 3:
            return
        med = [float(np.median([o[i] for o in self.arena_obs])) for i in range(4)]
        good = [o for o in self.arena_obs if all(abs(o[i] - med[i]) <= 3 for i in range(4))]
        if len(good) < 3:
            return
        new = (max(o[0] for o in good), max(o[1] for o in good), min(o[2] for o in good), min(o[3] for o in good))
        if new != self.arena:
            self.arena = new
            self.obst = None
            if not self.arena_logged:
                self.arena_logged = True
                self.log("小地圖：這一關是被圍牆圍起來的場地 → 走路、躲招都不會再往牆邊和角落擠")

    def _track_throne(self, red, now):
        """圍牆場地：頭目平常坐在場地上緣中間，小地圖上是一個不動的實心小紅點（會一大一小閃）。
        先認出王座的位置，之後每張畫面看紅點還在不在"""
        x0, y0, x1, y1 = self.arena
        n, _lab, st, cen = cv2.connectedComponentsWithStats(red.astype(np.uint8))
        pts = []
        for i in range(1, n):
            x, y, w, h, a = st[i]
            if 4 <= w <= 12 and 3 <= h <= 10 and 12 <= a <= 70 and a / float(w * h) >= 0.55:
                pts.append((float(cen[i][0]), float(cen[i][1])))
        if self.throne is None:
            mid = (x0 + x1) / 2.0
            for cx, cy in pts:
                if abs(cy - y0) <= 7 and abs(cx - mid) <= 0.2 * (x1 - x0):
                    self.throne_obs.append((now, cx, cy))
            self.throne_obs = [o for o in self.throne_obs if now - o[0] <= 30][-60:]
            if len(self.throne_obs) >= 8:
                mx_ = float(np.median([o[1] for o in self.throne_obs]))
                my_ = float(np.median([o[2] for o in self.throne_obs]))
                good = [o for o in self.throne_obs if math.hypot(o[1] - mx_, o[2] - my_) <= 2.5]
                # 同一個位置看到很多次、前後隔了 3 秒以上（不是剛好飄過去的東西）
                if len(good) >= 8 and good[-1][0] - good[0][0] >= 3.0:
                    self.throne = (mx_, my_)
                    self.throne_miss, self.throne_chk_t = None, now
            return
        tx, ty = self.throne
        gap = now - self.throne_chk_t > 1.0          # 中間有一段沒在看（選單蓋住）→ 重新計時
        self.throne_chk_t = now
        seen = any(math.hypot(cx - tx, cy - ty) <= 3.5 for cx, cy in pts)
        if not seen and self.pos is not None and math.hypot(self.pos[0] - tx, self.pos[1] - ty) < 12:
            seen = True                               # 自己的箭頭蓋住王座了 → 看不到，當成還在
        if seen:
            self.throne_miss = None
        elif self.throne_miss is None or gap:
            self.throne_miss = now

    def boss_away(self, now):
        """頭目是不是離開王座了（小地圖上王座的紅點連續 1 秒以上看不到）。不知道王座在哪就回傳 False"""
        if self.throne is None or self.throne_miss is None or now - self.throne_chk_t > 1.0:
            return False
        return now - self.throne_miss >= 1.0

    def arena_state(self):
        """在圍牆場地裡 → (往場地中央的方向, 離中央多遠 0=正中央 1=貼牆, 離最近的牆幾個小地圖像素)；不是就回傳 None"""
        if self.arena is None or self.pos is None:
            return None
        x0, y0, x1, y1 = self.arena
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        hw, hh = max(1.0, (x1 - x0) / 2.0), max(1.0, (y1 - y0) / 2.0)
        px, py = self.pos
        edge = max(abs(px - cx) / hw, abs(py - cy) / hh)
        wall = min(px - x0, x1 - px, py - y0, y1 - py)
        # 往中央的方向：哪一邊貼牆貼得兇，那一邊的分量就大（在角落就往斜對角走）
        vx, vy = (cx - px) / hw, (cy - py) / hh
        vx, vy = vx * abs(vx), vy * abs(vy)
        m = math.hypot(vx, vy)
        vec = (vx / m, vy / m) if m > 1e-6 else (0.0, 0.0)
        return vec, float(min(1.5, edge)), float(wall)

    # ---------- 地形 ----------
    def _obstacles(self, now):
        if self.obst is not None and now - self.obst_t < 0.5 and self.lut is not None:
            return self.obst
        if self.lut is None:
            self.lut, self.wlut = self._classify()
        blur = cv2.blur(self.bg, (3, 3))
        b = _bins(blur)
        obst = self.lut[b] & self.seen
        # 比旁邊地板暗很多的小塊（坑洞、石頭、柱子）：顏色規則抓不到小東西，用「跟周圍比」再抓一次
        v = cv2.cvtColor(blur, cv2.COLOR_BGR2HSV)[..., 2].astype(np.float32)
        loc = cv2.blur(v, (15, 15))
        obst |= (v < 0.7 * loc) & self.seen & ~self.wlut[b]
        # 單獨一兩個點的雜訊不算障礙（細細的牆是一長條，不會被刪掉）
        n, lab, st, _ = cv2.connectedComponentsWithStats(obst.astype(np.uint8), connectivity=8)
        small = np.zeros(n, bool)
        small[1:] = st[1:, 4] <= 2
        obst = obst & ~small[lab]
        if self.bumpc is not None and self.bumpc.shape == obst.shape:
            obst = obst | (self.bumpc >= 2)        # 不同場撞到 2 次以上的地方 = 真的有東西擋著
        if self.block is not None:
            if self.block.shape == obst.shape:
                obst = obst | (self.block > 0)
            else:
                self.block = None
        if self.arena is not None:
            # 圍牆場地：牆和牆外面都不能走（牆在小地圖上顏色跟地板差不多，靠顏色學不到）
            x0, y0, x1, y1 = self.arena
            obst = obst.copy()
            # （量到的範圍取的是最保守的，箭頭實際上還能再往牆靠 2 格左右 → 多留 3 格才算牆）
            obst[:max(0, y0 - 3), :] = True
            obst[y1 + 4:, :] = True
            obst[:, :max(0, x0 - 3)] = True
            obst[:, x1 + 4:] = True
        self.obst, self.obst_t = obst, now
        return obst

    def _classify(self):
        """每個顏色：能走 / 不能走。沒把握的顏色當作能走（最多就是跟以前一樣撞到，不會被困住）"""
        Wd, Od = _maxf3(self.wbins), _maxf3(self.obins)
        tot = float(self.wbins.sum())
        walk = Wd >= max(2.0, tot * 0.002)
        obst = (Od >= 2) & ~(walk & (Wd >= Od))          # 撞到過好幾次的顏色
        bad = _PRIOR.copy()
        if tot >= 25:                                     # 比地板暗很多、又沒走過的顏色（樹、石頭、坑洞）
            v = _BIN_HSV[:, 2]
            order = np.argsort(v)
            cw = np.cumsum(self.wbins[order])
            v_floor = v[order][np.searchsorted(cw, cw[-1] / 2)]
            bad |= (v < 0.6 * v_floor) & (Wd <= 0)
        return obst | (bad & ~walk), walk

    def samples(self):
        return int(self.wbins.sum())

    def ready(self, now):
        """位置是新的、地形也學到一些了，才拿來導航"""
        if self.disabled or self.pos is None or now - self.pos_t > 0.8 or self.bg is None:
            return False
        obst = self._obstacles(now)
        px, py = int(self.pos[0]), int(self.pos[1])
        y0, y1 = max(0, py - 12), min(obst.shape[0], py + 13)
        x0, x1 = max(0, px - 12), min(obst.shape[1], px + 13)
        free = 1.0 - obst[y0:y1, x0:x1].mean()
        if free < 0.15:     # 附近幾乎都說不能走 → 大概判斷錯了，先不用
            return False
        if not self.ready_logged:
            self.ready_logged = True
            self.log("小地圖導航啟動：前面有牆會先轉彎")
        return True

    def free_dist(self, d, maxr, start=None):
        obst = self._obstacles(time.time())
        x, y = start if start is not None else self.pos
        H, W = obst.shape
        r = 1.0
        while r <= maxr:
            px, py = int(round(x + d[0] * r)), int(round(y + d[1] * r))
            if not (0 <= px < W and 0 <= py < H) or obst[py, px]:
                return r - 0.5
            r += 0.5
        return maxr

    def _cands(self):
        return _DIRS8 if self.keys else _DIRS16

    # ---------- 給移動用的 ----------
    def steer(self, d, need=None):
        """d：想走的方向。前面 need 個小地圖像素內有障礙 → 換成最接近、走得通的方向"""
        if d is None:
            return d
        need = min(LOOK, need if need is not None else LOOK)
        if need < 1.5:
            return d
        q = key_dir(d) if self.keys else _norm(d)
        if q is None:
            return d
        if self.free_dist(q, need) >= need - 0.01:
            self.steer_last = None
            return d
        cands = sorted(self._cands(), key=lambda c: -(c[0] * d[0] + c[1] * d[1]))
        # 剛換過的方向還走得通，就多走一下（避免上、下來回抖）
        if self.steer_last is not None and self.free_dist(self.steer_last, need) >= need - 0.01:
            dot = self.steer_last[0] * d[0] + self.steer_last[1] * d[1]
            if dot > 0 or (dot > -0.3 and time.time() - self.steer_t < 0.8):
                return self.steer_last
        best, best_f = None, self.free_dist(q, need)
        for c in cands:
            if c[0] * d[0] + c[1] * d[1] < -0.72:        # 不要往回走超過 135°
                break
            f = self.free_dist(c, need)
            if f >= need - 0.01:
                self.steer_last, self.steer_t = c, time.time()
                self.stats["steer"] += 1
                return c
            if f > best_f + 1:
                best, best_f = c, f
        if best is not None:
            self.steer_last, self.steer_t = best, time.time()
            self.stats["steer"] += 1
            return best
        return d

    def explore_dir(self, cur=None):
        """沒有東西可撿時要往哪走：前面空曠、又還沒走過的方向"""
        obst = self._obstacles(time.time())
        best, best_s = None, -1e9
        for c in self._cands():
            f = self.free_dist(c, 30)
            if f < 4:
                continue
            new = tot = 0
            r = 3.0
            while r <= f:
                x, y = int(self.pos[0] + c[0] * r), int(self.pos[1] + c[1] * r)
                if 0 <= y < obst.shape[0] and 0 <= x < obst.shape[1]:
                    tot += 1
                    new += self.visit is None or not self.visit[y, x]
                r += 1.0
            nov = new / tot if tot else 0
            s = f / 30 + 0.8 * nov + random.uniform(0, 0.15)
            if cur is not None:
                s += 0.35 * (c[0] * cur[0] + c[1] * cur[1])
            if s > best_s:
                best, best_s = c, s
        return best

    def escape_dir(self, d):
        """撞到東西：記住那裡，往最空曠、跟原本方向差 90° 以上的方向離開"""
        best, best_s = None, -1e9
        for c in self._cands():
            if d is not None and c[0] * d[0] + c[1] * d[1] > 0.3:
                continue
            f = self.free_dist(c, 15)
            s = f + random.uniform(0, 2.0)
            if s > best_s:
                best, best_s = c, s
        return best

    # ---------- 小地圖上的寶箱、磁鐵 ----------
    def _find_icons(self, red, gold):
        """寶箱 = 金色圖示；磁鐵 = 紅色 U 字（上面中間是空的，自己的箭頭是實心三角形）"""
        chests = []
        g = cv2.dilate(gold.astype(np.uint8), np.ones((3, 3), np.uint8))
        n, _lab, st, _ = cv2.connectedComponentsWithStats(g)
        for i in range(1, n):
            x, y, w, h, a = st[i]
            if 8 <= w <= 60 and 6 <= h <= 60 and a >= 30:
                chests.append((x + w / 2.0, y + h / 2.0))
        magnets = []
        n, lab, st, _ = cv2.connectedComponentsWithStats(red.astype(np.uint8))
        for i in range(1, n):
            x, y, w, h, a = st[i]
            if not (8 <= w <= 20 and 5 <= h <= 14 and 25 <= a <= 140):
                continue
            comp = lab[y:y + h, x:x + w] == i
            if comp[:max(1, h // 2), w // 3:w - w // 3].mean() > 0.35:
                continue
            cx, cy = x + w / 2.0, y + h / 2.0
            if self.pos is not None and math.hypot(cx - self.pos[0], cy - self.pos[1]) < 8:
                continue        # 自己的箭頭
            magnets.append((cx, cy))
        if self.portraits:      # 大頭照裡面的顏色不是寶箱／磁鐵
            inside = lambda p: any(math.hypot(p[0] - x, p[1] - y) <= r + 1 for x, y, r, _k in self.portraits)
            chests = [p for p in chests if not inside(p)]
            magnets = [p for p in magnets if not inside(p)]
        self.chest_pts, self.magnet_pts = chests, magnets

    def _is_banned(self, x, y, now):
        self.banned = [b for b in self.banned if b[2] > now]
        return any(math.hypot(x - bx, y - by) < 5 for bx, by, _ in self.banned)

    def magnet_near(self):
        if self.pos is None:
            return False
        g = self.goal          # 正在去撿的磁鐵（快到時會被自己的箭頭蓋住，看不到也算）
        if g is not None and g[2] == "magnet" and math.hypot(g[0] - self.pos[0], g[1] - self.pos[1]) <= MAGNET_NEAR:
            return True
        return any(math.hypot(x - self.pos[0], y - self.pos[1]) <= MAGNET_NEAR for x, y in self.magnet_pts)

    def goal_close(self):
        """快走到寶箱／磁鐵了（最後幾步直接走過去）"""
        g = self.goal
        return g is not None and self.pos is not None and math.hypot(g[0] - self.pos[0], g[1] - self.pos[1]) < 6

    def goal_dir(self, now, only_magnet=False):
        """畫面上沒東西撿時：往小地圖上最近的磁鐵／寶箱走（磁鐵優先）。回傳方向或 None"""
        if self.pos is None:
            return None
        px, py = self.pos
        if now - self.goal_call_t > 1.0:      # 中間去撿畫面上的東西了 → 重新計時
            self.goal_best, self.goal_best_t, self.goal_arrive_t = None, now, None
        self.goal_call_t = now
        cands = [(x, y, "magnet") for x, y in self.magnet_pts]
        if not only_magnet:
            cands += [(x, y, "chest") for x, y in self.chest_pts]
        cands = [c for c in cands if not self._is_banned(c[0], c[1], now)]
        if only_magnet:
            cands = [c for c in cands if math.hypot(c[0] - px, c[1] - py) <= MAGNET_NEAR]
        g = self.goal
        if g is not None and only_magnet and g[2] != "magnet":
            g = self.goal = None            # 只找磁鐵的時候，原本要去的寶箱先放著
            self.goal_path, self.goal_arrive_t = None, None
        if g is not None:
            same = [c for c in cands if c[2] == g[2] and math.hypot(c[0] - g[0], c[1] - g[1]) < 4]
            gd = math.hypot(g[0] - px, g[1] - py)
            if same:
                if math.hypot(same[0][0] - g[0], same[0][1] - g[1]) > 1.5:
                    self.goal_path_t = 0
                g = self.goal = same[0]
                self.goal_seen_t = now
            elif gd < 11 and now - self.goal_seen_t < 6 and gd >= 1.5:
                pass    # 靠近時圖示被自己的箭頭蓋住了 → 照記住的位置繼續走過去
            else:
                if gd < 11:
                    self.stats["picked"] += 1      # 走到了／圖示消失了 = 撿到了
                g = self.goal = None
                self.goal_path, self.goal_arrive_t = None, None
        if g is None:
            if not cands:
                return None
            val = {"magnet": 3.0, "chest": 1.0}
            g = self.goal = max(cands, key=lambda c: val[c[2]] / (math.hypot(c[0] - px, c[1] - py) + 8))
            self.goal_path, self.goal_path_t, self.goal_arrive_t = None, 0.0, None
            self.goal_seen_t = now
            self.goal_best, self.goal_best_t = None, now
            self.stats["goals"] += 1
            if now - self.goal_log_t > 10:
                self.goal_log_t = now
                self.log("小地圖：畫面上沒東西撿 → 往" + ("磁鐵" if g[2] == "magnet" else "寶箱") + "走"
                         if not only_magnet else "小地圖：附近有磁鐵 → 先去撿")
        gx, gy = g[0], g[1]
        dist = math.hypot(gx - px, gy - py)
        # 6 秒都沒有更接近 → 大概走不過去，先跳過這個
        if self.goal_best is None or dist < self.goal_best - 1.5:
            self.goal_best, self.goal_best_t = dist, now
        elif now - self.goal_best_t > 6:
            self.banned.append((gx, gy, now + 60))
            self.stats["unreach"] += 1
            self.goal, self.goal_path = None, None
            return None
        # 走到了圖示卻一直還在 → 撿不到，先跳過
        if dist < 2.5:
            if self.goal_arrive_t is None:
                self.goal_arrive_t = now
            elif now - self.goal_arrive_t > 4:
                self.banned.append((gx, gy, now + 60))
                self.goal = None
                return None
        if self.goal_path is None or now - self.goal_path_t > 1.2:
            obst = self._obstacles(now).copy()
            H, W = obst.shape
            sx, sy = int(min(max(px, 0), W - 1)), int(min(max(py, 0), H - 1))
            ex, ey = int(min(max(gx, 0), W - 1)), int(min(max(gy, 0), H - 1))
            obst[max(0, sy - 2):sy + 3, max(0, sx - 2):sx + 3] = False
            obst[max(0, ey - 3):ey + 4, max(0, ex - 3):ex + 4] = False   # 圖示蓋住的地方
            path = astar(obst, (sx, sy), (ex, ey), max_nodes=25000)
            self.goal_path_t = now
            if path is None:
                self.stats["unreach"] += 1
                self.banned.append((gx, gy, now + 30))     # 走不到 → 30 秒內先不去
                self.goal, self.goal_path = None, None
                return None
            self.goal_path = path
        if dist < 6:        # 最後幾步：直接走過去（圖示底下的地形看不到，不要被當成牆）
            return _norm((gx - px, gy - py))
        path = self.goal_path
        i0 = min(range(len(path)), key=lambda i: math.hypot(path[i][0] - px, path[i][1] - py))
        wp = next((p for p in path[i0:] if math.hypot(p[0] - px, p[1] - py) >= 4), path[-1])
        nd = _norm((wp[0] - px, wp[1] - py))
        if nd is None:
            nd = _norm((gx - px, gy - py))
        if nd is None:
            return None
        return self.steer(nd, need=min(LOOK, math.hypot(wp[0] - px, wp[1] - py)))

    def hunt_dir(self, now):
        """小地圖上有薩滿圖騰／施法者（圓形大頭照）→ 往最近的一個走過去，到了就在旁邊繞著打
        （技能會自己打附近的東西）。不打掉的話它會一直放紫色的範圍技，而且會越來越多隻。
        回傳 (方向, 距離〔小地圖像素〕, 種類)；沒有目標回傳 None"""
        if self.pos is None or now - self.pos_t > 1.0:
            return None
        px, py = self.pos
        self.hunt_ban = [b for b in self.hunt_ban if b[2] > now]
        cands = [s for s in self.shamans
                 if not any(math.hypot(s["x"] - bx, s["y"] - by) < 8 for bx, by, _u in self.hunt_ban)]
        h = self.hunt
        if h is not None and not any(s is h for s in cands):
            h = self.hunt = None
            self.hunt_path = None
        if h is None:
            if not cands:
                return None
            h = self.hunt = min(cands, key=lambda s: math.hypot(s["x"] - px, s["y"] - py))
            h.update(best=None, best_t=now, ring_t=None, spin=h.get("spin", 1.0), call_t=now)
            self.hunt_path, self.hunt_path_t = None, 0.0
            if not h.get("hunted"):
                h["hunted"] = True
                self.stats["shaman_hunt"] += 1
                self.log(f"小地圖：過去打{SHAMAN_NAME[h['kind']]}（不打掉會一直放紫色的範圍技）")
        # 中間停下來去做別的（躲預警、選單、頭目戰）的時間不算：「走不過去」「打太久」只看真的在追的時間
        gap = now - h.get("call_t", now)
        if gap > 1.0:
            h["best_t"] += gap
            if h.get("ring_t") is not None:
                h["ring_t"] += gap
        h["call_t"] = now
        gx, gy = h["x"], h["y"]
        dist = math.hypot(gx - px, gy - py)
        if dist <= HUNT_NEAR:
            if h["ring_t"] is None:
                h["ring_t"] = now
            elif now - h["ring_t"] > HUNT_GIVEUP:
                self.hunt_ban.append((gx, gy, now + 45))
                self.log(f"小地圖：{SHAMAN_NAME[h['kind']]}打了 {int(HUNT_GIVEUP)} 秒圖示還在 → 先去別的地方，等一下再回來")
                self.hunt, self.hunt_path = None, None
                return None
            # 在旁邊繞圈（站著不動最容易被範圍技打中）：沿著圓周走，太遠就往裡靠、太近就往外
            if dist < 0.5:
                rx, ry = 1.0, 0.0
            else:
                rx, ry = (px - gx) / dist, (py - gy) / dist
            tx, ty = -ry * h["spin"], rx * h["spin"]
            if self.free_dist(key_dir((tx, ty)) or (tx, ty), 2.5) < 2.5 - 0.01:
                h["spin"] = -h["spin"]              # 前面是牆 → 反方向繞
                tx, ty = -tx, -ty
            k = max(-1.0, min(1.0, (dist - HUNT_RING) / HUNT_RING))
            d = _norm((tx - k * rx, ty - k * ry))
            return (d, dist, h["kind"]) if d is not None else None
        h["ring_t"] = None
        if self.hunt_path is None or now - self.hunt_path_t > 1.2:
            obst = self._obstacles(now).copy()
            H, W = obst.shape
            sx, sy = int(min(max(px, 0), W - 1)), int(min(max(py, 0), H - 1))
            ex, ey = int(min(max(gx, 0), W - 1)), int(min(max(gy, 0), H - 1))
            obst[max(0, sy - 2):sy + 3, max(0, sx - 2):sx + 3] = False
            cv2.circle(obst.view(np.uint8), (ex, ey), 5, 0, -1)      # 圖示蓋住的地方看不到地形
            self.hunt_path = astar(obst, (sx, sy), (ex, ey), max_nodes=25000)
            self.hunt_path_t = now
        path = self.hunt_path
        # 有沒有越走越近：要繞路的時候直線距離會先變遠，所以看「剩下的路還有多長」
        i0 = min(range(len(path)), key=lambda i: math.hypot(path[i][0] - px, path[i][1] - py)) if path else 0
        left = float(len(path) - i0) if path else dist
        if h["best"] is None or left < h["best"] - 1.5:
            h["best"], h["best_t"] = left, now
        elif now - h["best_t"] > HUNT_STALL:
            self.hunt_ban.append((gx, gy, now + 40))
            self.stats["unreach"] += 1
            self.log(f"小地圖：{SHAMAN_NAME[h['kind']]}走不過去 → 先跳過這一個")
            self.hunt, self.hunt_path = None, None
            return None
        if not path:        # 小地圖上找不到路（地形還沒學完）→ 直接朝它走，走不動會自己跳過
            d = _norm((gx - px, gy - py))
            return (self.steer(d, need=min(LOOK, dist)), dist, h["kind"]) if d is not None else None
        wp = next((p for p in path[i0:] if math.hypot(p[0] - px, p[1] - py) >= 4), path[-1])
        nd = _norm((wp[0] - px, wp[1] - py)) or _norm((gx - px, gy - py))
        if nd is None:
            return None
        return self.steer(nd, need=min(LOOK, math.hypot(wp[0] - px, wp[1] - py))), dist, h["kind"]

    def mark_block(self, d, now):
        """撞到東西的地方（自己前面一點）記成障礙，這場都會避開"""
        if self.pos is None or now - self.pos_t > 1.0 or d is None or self.block is None:
            return
        H, W = self.block.shape
        if self.bumpc is None or self.bumpc.shape != (H, W):
            self.bumpc = np.zeros((H, W), np.uint8)
        hit = np.zeros((H, W), np.uint8)
        for k in (2.0, 3.0):
            cv2.circle(hit, (int(round(self.pos[0] + d[0] * k)), int(round(self.pos[1] + d[1] * k))), 1, 1, -1)
        self.bumpc = np.minimum(self.bumpc.astype(np.int16) + hit, 250).astype(np.uint8)
        self.dirty = True
        blur = cv2.blur(self.bg, (3, 3)) if self.bg is not None else None
        for k in (2.0, 3.0, 4.5, 6.0):
            x, y = int(round(self.pos[0] + d[0] * k)), int(round(self.pos[1] + d[1] * k))
            cv2.circle(self.block, (x, y), 1, 1, -1)
            # 記住撞到的顏色（同一張地圖的牆通常同一個顏色）
            if k <= 4.5 and blur is not None and 0 <= x < W and 0 <= y < H and self.seen[y, x] \
                    and (self.cover is None or not self.cover[y, x]):
                self.obins[_bins(blur[y:y + 1, x:x + 1])[0, 0]] += 1
                self.lut = None
                self.dirty = True
        self.obst = None
        self.goal_path_t = 0        # 重新規劃去寶箱／磁鐵的路

    def add_items(self, pts, center, now):
        """畫面上的金幣／礦石／寶箱都掉在走得到的地方 → 那裡的顏色算能走"""
        if self.pos is None or now - self.pos_t > 0.5 or self.bg is None or len(self.scale_obs) < 5 \
                or self.cover is None or now < getattr(self, "items_next", 0):
            return
        self.items_next = now + 0.5
        H, W = self.seen.shape
        blur = None
        for x, y in pts[:30]:
            dx, dy = x - center[0], y - center[1]
            if math.hypot(dx, dy) > 350:
                continue
            mx, my = int(round(self.pos[0] + dx / self.scale)), int(round(self.pos[1] + dy / self.scale))
            if not (0 <= mx < W and 0 <= my < H) or not self.seen[my, mx] or self.cover[my, mx]:
                continue
            if blur is None:
                blur = cv2.blur(self.bg, (3, 3))
            self.wbins[_bins(blur[my:my + 1, mx:mx + 1])[0, 0]] += 0.25
            self.lut = None

    def route(self, d, dist_screen, now):
        """往畫面上的目標走：中間有障礙就在小地圖上繞路；完全走不到回傳 None"""
        if d is None:
            return d
        s = self.scale or DEFAULT_SCALE
        r = dist_screen / s
        if r < 2.0:
            return d
        rr = min(r, 40.0)
        if self.free_dist(d, rr) >= rr - 0.6:
            return self.steer(d, need=r)
        px, py = self.pos
        gx, gy = px + d[0] * r, py + d[1] * r
        rc = self.route_cache
        if rc and now - rc[0] < 0.6 and math.hypot(rc[1][0] - gx, rc[1][1] - gy) < 4 and \
                math.hypot(rc[2][0] - px, rc[2][1] - py) < 3:
            path = rc[3]
        else:
            obst = self._obstacles(now)
            H, W = obst.shape
            x0, y0 = int(max(0, min(px, gx) - 25)), int(max(0, min(py, gy) - 25))
            x1, y1 = int(min(W, max(px, gx) + 26)), int(min(H, max(py, gy) + 26))
            win = obst[y0:y1, x0:x1].copy()
            sx, sy = int(px) - x0, int(py) - y0
            ex = int(min(max(gx - x0, 0), win.shape[1] - 1))
            ey = int(min(max(gy - y0, 0), win.shape[0] - 1))
            win[max(0, sy - 2):sy + 3, max(0, sx - 2):sx + 3] = False   # 自己站的地方
            win[max(0, ey - 2):ey + 3, max(0, ex - 2):ex + 3] = False   # 目標附近
            p = astar(win, (sx, sy), (ex, ey))
            path = [(x + x0, y + y0) for x, y in p] if p else None
            self.route_cache = (now, (gx, gy), (px, py), path)
            if path is None:
                self.stats["unreach"] += 1
            else:
                self.stats["reroute"] += 1
        if path is None:
            return None
        wp = next((p for p in path if math.hypot(p[0] - px, p[1] - py) >= 4), path[-1])
        nd = _norm((wp[0] - px, wp[1] - py))
        if nd is None:
            return d
        return self.steer(nd, need=math.hypot(wp[0] - px, wp[1] - py))

    # ---------- 除錯圖 ----------
    def debug_image(self, d=None):
        if self.bg is None:
            return None
        obst = self._obstacles(time.time())
        img = self.bg.copy()
        img[obst] = (img[obst] * 0.4 + np.array([0, 0, 200]) * 0.6).astype(np.uint8)
        img[~self.seen] = (img[~self.seen] * 0.5).astype(np.uint8)
        img = cv2.resize(img, None, fx=3, fy=3, interpolation=cv2.INTER_NEAREST)
        for t in self.trail[-200:]:
            cv2.circle(img, (int(t[1] * 3), int(t[2] * 3)), 1, (255, 255, 0), -1)
        for x, y in self.chest_pts:
            cv2.rectangle(img, (int(x * 3) - 15, int(y * 3) - 12), (int(x * 3) + 15, int(y * 3) + 12), (0, 215, 255), 2)
        for x, y in self.magnet_pts:
            cv2.circle(img, (int(x * 3), int(y * 3)), 16, (255, 0, 255), 2)
        if self.goal_path:
            for a, b in zip(self.goal_path, self.goal_path[1:]):
                cv2.line(img, (a[0] * 3, a[1] * 3), (b[0] * 3, b[1] * 3), (0, 255, 0), 2)
        if self.arena is not None:
            x0, y0, x1, y1 = self.arena
            cv2.rectangle(img, (x0 * 3, y0 * 3), (x1 * 3 + 2, y1 * 3 + 2), (255, 255, 0), 1)
        if self.pos is not None:
            p = (int(self.pos[0] * 3), int(self.pos[1] * 3))
            cv2.circle(img, p, 6, (0, 255, 0), 2)
            if d is not None:
                cv2.arrowedLine(img, p, (int(p[0] + d[0] * 30), int(p[1] + d[1] * 30)), (0, 255, 255), 2)
        txt = f"{self.name or '?'} samples={self.samples()} scale={self.scale or 0:.1f}"
        cv2.putText(img, txt.encode("ascii", "replace").decode(), (4, 14), cv2.FONT_HERSHEY_SIMPLEX,
                    0.45, (255, 255, 255), 1)
        return img


# ---------------------------------------------------------------------
#  保險：小地圖任何地方出錯，只會關掉這場的小地圖功能，不會讓整個程式停掉
# ---------------------------------------------------------------------
def _safe(name, default):
    fn = getattr(MiniMap, name)

    def wrapper(self, *a, **k):
        if self.disabled:
            return default(a) if callable(default) else default
        try:
            return fn(self, *a, **k)
        except Exception as e:
            if not self.err_logged:
                self.log(f"小地圖出錯（這場先不用小地圖，照舊走路）：{e}")
                self.err_logged = True
            self.disabled = True
            return default(a) if callable(default) else default
    wrapper.__name__ = name
    setattr(MiniMap, name, wrapper)


for _n, _d in (("ready", False), ("steer", lambda a: a[0] if a else None),
               ("route", lambda a: a[0] if a else None), ("goal_dir", None), ("explore_dir", None),
               ("escape_dir", None), ("mark_block", None), ("add_items", None), ("magnet_near", False),
               ("goal_close", False), ("debug_image", None), ("save", None),
               ("free_dist", lambda a: a[1] if len(a) > 1 else 0.0), ("arena_state", None), ("boss_away", False),
               ("hunt_dir", None)):
    _safe(_n, _d)
