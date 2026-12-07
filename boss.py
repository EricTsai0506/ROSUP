"""頭目戰：看地上的紅色預警範圍（直線雷射、粉紅圓圈、一圈一圈的波紋），角色站在裡面就往最近的安全處走。

全部只看畫面顏色，在本機計算，不碰遊戲資料。
"""
import math
import os

import cv2
import numpy as np

DS = 4                 # 縮小倍數（1264x921 → 316x230，夠快）
CHAR_R = 34            # 角色腳下要保持安全的半徑（原始像素）
MIN_BLOB = 1000        # 小於這個面積（原始像素）的紅色塊當成雜訊（技能特效、數字）
# 「新變紅」的塊要夠大或夠長才算預警：自己的火狩（繞著角色轉的火焰）、打中怪的特效都是小塊
NEW_MIN_AREA = 3500
NEW_MIN_LEN = 150
DIRS = 24
LANTERN_R = 16         # 燈籠周圍（縮小後格數）不算


def danger_mask(frame, extra=None):
    """回傳縮小後的危險區（uint8 0/1）。畫面上方的血條、左上頭像、右上小地圖、下方技能欄不算。"""
    small = cv2.resize(frame, (frame.shape[1] // DS, frame.shape[0] // DS), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    b, g, r = [small[:, :, i].astype(np.int16) for i in range(3)]
    rg = (r - np.maximum(g, b)) >= 12
    # 預警範圍是半透明的紅／粉紅（色相 158~179）；蓋在藍色水面上會偏成橘紅（色相 0~8）
    m1 = (h >= 158) & (s >= 45) & (s <= 150) & (v >= 60) & rg
    m2 = (h <= 8) & (s >= 45) & (s <= 140) & (v >= 60) & rg
    # 紅燈籠（很飽和的深紅）和它照在地上的橘紅光 → 色相 0~8 那部分在燈籠附近不算
    lan = (((h >= 172) | (h <= 10)) & (s >= 150) & (v >= 35)).astype(np.uint8)
    lan = cv2.morphologyEx(lan, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    if lan.any():
        lan = cv2.dilate(lan, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * LANTERN_R + 1,) * 2))
        m2 &= lan == 0
    # 只看顏色會把紅地板、紫色地面、燈籠光也算進去 → 只有沒有鏡頭資料時才用；
    # 有鏡頭資料時只用 extra（跟幾秒前同一塊地面比，新變紅／新變粉紅的地方）
    temporal = extra is not None
    m = (extra.astype(bool) if temporal else (m1 | m2)).astype(np.uint8)
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    H, W = m.shape
    # 介面區塊
    m[:int(H * 0.13), :int(W * 0.36)] = 0           # 頭像、HP
    m[:int(H * 0.24), int(W * 0.25):int(W * 0.76)] = 0  # 計時、頭目血條
    m[:int(H * 0.31), int(W * 0.80):] = 0           # 小地圖
    m[int(H * 0.82):, int(W * 0.33):int(W * 0.67)] = 0  # 技能欄
    n, lab, st, _ = cv2.connectedComponentsWithStats(m, 8)
    keep = np.zeros(n, np.uint8)
    if temporal:
        area = st[1:, cv2.CC_STAT_AREA] * DS * DS
        long_ = np.maximum(st[1:, cv2.CC_STAT_WIDTH], st[1:, cv2.CC_STAT_HEIGHT]) * DS
        keep[1:] = (area >= NEW_MIN_AREA) | ((long_ >= NEW_MIN_LEN) & (area >= MIN_BLOB))
    else:
        keep[1:] = st[1:, cv2.CC_STAT_AREA] * DS * DS >= MIN_BLOB
    return keep[lab]


def _disk_hit(mask, x, y, r, r_in=0):
    """(x, y) 是縮小後座標；回傳半徑 r 內（r_in 以外）危險的比例"""
    H, W = mask.shape
    x0, x1 = max(0, int(x - r)), min(W, int(x + r) + 1)
    y0, y1 = max(0, int(y - r)), min(H, int(y + r) + 1)
    if x0 >= x1 or y0 >= y1:
        return 1.0      # 畫面外當成不知道 → 不去
    sub = mask[y0:y1, x0:x1]
    yy, xx = np.ogrid[y0:y1, x0:x1]
    d2 = (xx - x) ** 2 + (yy - y) ** 2
    disk = (d2 <= r * r) & (d2 >= r_in * r_in)
    tot = disk.sum()
    return float(sub[disk].sum()) / tot if tot else 1.0


def lantern_core(hsv):
    h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    return (((h <= 10) | (h >= 170)) & (s >= 150) & (v >= 60)).astype(np.uint8)


def lantern_mask(hsv, past=None, center=None):
    """紅燈籠：飽和的深紅色、圓圓一團（預警範圍的紅框是細長的線，不會算進來）。回傳燈籠和它周圍的光暈。
    past = 幾秒前同一塊地面的深紅團；燈籠一直都在，剛出現的（例如預警交會的中心）不算燈籠"""
    core = lantern_core(hsv)
    n, lab, st, cen = cv2.connectedComponentsWithStats(core, 8)
    keep = np.zeros(n, np.uint8)
    for k in range(1, n):
        x, y, w, hh, a = st[k]
        if 6 <= a <= 400 and a / float(w * hh) >= 0.45 and max(w, hh) <= 2.2 * min(w, hh):
            # 角色腳下剛出現的一團紅 → 多半是預警交會的中心，不當燈籠
            if center is not None and math.hypot(cen[k][0] - center[0], cen[k][1] - center[1]) < 22 \
                    and (past is None or past[lab == k].mean() < 0.3):
                continue
            keep[k] = 1
    m = keep[lab]
    if m.any():
        m = cv2.dilate(m, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * GLOW_R + 1,) * 2))
    return m


def _redness(frame):
    """縮小後每格的「偏紅程度」R-(G+B)/2，和色相、飽和度"""
    red, _purp, hsv = _colors(frame)
    return red, hsv


def _colors(frame):
    """縮小後每格的「偏紅程度」R-(G+B)/2、「偏紫程度」(R+B)/2-G，和色相、飽和度"""
    small = cv2.resize(frame, (frame.shape[1] // DS, frame.shape[0] // DS), interpolation=cv2.INTER_AREA)
    b, g, r = [small[:, :, i].astype(np.int16) for i in range(3)]
    red = r - (g + b) // 2
    purp = (r + b) // 2 - g
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    return red, purp, hsv


def fill_rings(strong, pd, valid):
    """紫色圓圈預警只有外框和中間一圈是明顯的紫色，圈內是很淡的半透明 → 把「被紫色框住、裡面也稍微偏紫」的洞補滿。
    整片斜線交叉成格子時，格子中間是原本的地面（沒有變紫）→ 不補，那裡是安全的空格"""
    m = cv2.morphologyEx(strong, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    H, W = m.shape
    cs, hier = cv2.findContours(m, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    if hier is None:
        return m
    out = m.copy()
    for i, c in enumerate(cs):
        if hier[0][i][3] < 0:               # 外輪廓，不是洞
            continue
        a = cv2.contourArea(c)
        if a < RING_MIN_HOLE or a > 0.3 * H * W:
            continue
        hole = np.zeros((H, W), np.uint8)
        cv2.drawContours(hole, cs, i, 1, -1)
        sel = (hole > 0) & (m == 0) & valid
        if sel.sum() < 0.5 * a:
            continue
        if float(np.median(pd[sel])) >= RING_FILL:
            out |= hole
    return out


GLOW_R = 34           # 燈籠光暈半徑（縮小後格數）
NEW_RED = 18          # 跟 0.4~3 秒前同一塊地面比，偏紅多這麼多 → 新出現的紅色預警
HIST_SEC = 3.0
ARENA_IN, ARENA_EDGE = 0.35, 0.8   # 圍牆場地：離中央超過 35% 開始往回拉，80% 以上全力往回
ARENA_PULL = 2.8
SENS_RING, SENS_NEAR, SENS_CLEAR = 0.10, 0.045, 1.6   # 單挑時的判斷：周圍一圈、附近（2 倍半徑）、閃避時多留的距離
GRASS_RED = 35        # 草地上的紅色預警（偏橘）：要比原本的地面紅這麼多
# 紫色預警（加強選項「薩滿施法者／薩滿圖騰」放的整排斜線、圓圈，還有 MVP 的紫色扇形）
NEW_PURPLE = 14       # 跟幾秒前同一塊地面比，偏紫多這麼多 → 新出現的紫色預警
RING_FILL = 4         # 圓圈裡面（半透明）至少要偏紫這麼多才算圈內
RING_MIN_HOLE = 60    # 被紫色框住的洞至少這麼大（縮小後格數）才補
GAP_R, GAP_FAR, GAP_GAIN = 0.6, 150, 60   # 空隙用的小安全圈（比例）；安全點比這個遠才改找空隙；空隙至少要近這麼多才用
PURPLE_MIN = 150      # 畫面上的紫色預警至少這麼多格（縮小後）才算「現在有紫色預警」


# ---- 頭目在畫面上的位置（目前是犬妖首領：一大團尖刺狀的橘紅色鬃毛）----
# 用一張縮小 1/4 的「紅色區域」圖樣去比對（每張畫面約 10 毫秒）。紅色預警（扇形、直線）也是紅的，
# 靠兩個條件分開：預警是填滿的平面（框裡紅色比例高）、鬃毛有深色條紋（紅色像素的亮度分散）
BOSS_TPL = "boss_kobold.png"
BOSS_SCORE, BOSS_FILL_MAX, BOSS_TEX_MIN = 0.62, 0.62, 22
BOSS_KEEP = 1.2          # 這麼多秒沒再看到 → 當作不知道頭目在哪
BOSS_JUMP = 350          # 一下子跳超過這麼遠（像素），要連續看到兩次才相信
BOSS_R = 115             # 頭目身體周圍這麼大的範圍當成危險區（貼身就閃開）
BOSS_FAR = 420           # 頭目在這個距離內：繞圈時方向要偏向遠離頭目
BOSS_W = 4.0             # 「遠離頭目」在選方向時的份量（其他項目加起來大約 2～5）


class BossLocator:
    def __init__(self, tpl_path=None):
        self.tpls = []
        if tpl_path and os.path.exists(tpl_path):
            t = cv2.imread(tpl_path, cv2.IMREAD_GRAYSCALE)
            if t is not None:
                self.tpls.append(t.astype(np.float32) / 255.0)
        self.pos = None          # 世界座標（跟鏡頭位移同一套）
        self.t = 0.0
        self.cand = None
        self.stats = {"seen": 0, "frames": 0}

    def reset(self):
        self.pos, self.t, self.cand = None, 0.0, None

    def _match(self, frame):
        H, W = frame.shape[:2]
        small = cv2.resize(frame, (W // DS, H // DS), interpolation=cv2.INTER_AREA)
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        h, sat, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
        m = ((h <= 14) | (h >= 176)) & (sat >= 100) & (v >= 90)
        p = cv2.GaussianBlur(m.astype(np.float32), (0, 0), 0.8)
        h2, w2 = p.shape
        p[:int(h2 * 0.16)] = 0                      # 上方的頭目血條、計時器
        p[int(h2 * 0.85):] = 0                      # 下方的技能列
        p[:int(h2 * 0.29), int(w2 * 0.81):] = 0     # 小地圖
        best = None
        for t in self.tpls:
            if t.shape[0] >= h2 or t.shape[1] >= w2:
                continue
            r = cv2.matchTemplate(p, t, cv2.TM_CCORR_NORMED)
            _mn, mx, _l, loc = cv2.minMaxLoc(r)
            if best is None or mx > best[0]:
                best = (mx, loc, t.shape)
        if best is None:
            return None
        mx, (lx, ly), (th, tw) = best
        sub = m[ly:ly + th, lx:lx + tw]
        fill = float(sub.mean())
        vr = v[ly:ly + th, lx:lx + tw][sub]
        tex = float(vr.std()) if vr.size > 20 else 0.0
        if mx < BOSS_SCORE or fill > BOSS_FILL_MAX or tex < BOSS_TEX_MIN:
            return None
        return ((lx + tw / 2.0) * DS, (ly + th / 2.0) * DS)

    def update(self, frame, now, world, lc):
        """回傳頭目在畫面上的位置 (x, y)，不知道就回傳 None"""
        self.stats["frames"] += 1
        hit = self._match(frame) if self.tpls else None
        if hit is not None and world is not None:
            wp = (hit[0] - lc[0] + world[0], hit[1] - lc[1] + world[1])
            far = self.pos is not None and now - self.t < 0.6 and \
                math.hypot(wp[0] - self.pos[0], wp[1] - self.pos[1]) > BOSS_JUMP
            if far:                                 # 跳太遠：可能是看錯，要再看到一次
                c = self.cand
                if c is not None and now - c[1] < 0.6 and math.hypot(wp[0] - c[0][0], wp[1] - c[0][1]) < 120:
                    self.pos, self.t, self.cand = wp, now, None
                else:
                    self.cand = (wp, now)
            else:
                self.pos, self.t, self.cand = wp, now, None
                self.stats["seen"] += 1
        if self.pos is None or now - self.t > BOSS_KEEP or world is None:
            return None
        return (self.pos[0] - world[0] + lc[0], self.pos[1] - world[1] + lc[1])


class BossDodge:
    def __init__(self):
        self.hist = []        # (時間, 偏紅程度, 世界座標)
        self.mask = None
        self.mask_t = 0
        self.dir = None
        self.until = 0
        self.stats = {"dodge": 0}
        self.active_since = None
        # 頭目貼身單挑時（例如哥布靈王離開王座衝過來）：預警離角色很近就先閃、閃的時候多留一點距離
        self.sens = False
        # 走不通的方向（被樹、岩石、斷崖擋住）：[(方向, 到什麼時候為止)]
        self.blocked = []
        # 紫色預警（薩滿）：最後一次看到的時間、目前的範圍（縮小後 0/1）
        self.purple_on = True
        self.purple_t = 0.0
        self.purple = None
        self.boss = None         # 頭目在畫面上的位置（這一張畫面），不知道是 None

    def _new_red(self, frame, now, world, lc=None):
        """跟前幾秒「同一塊地面」比較，新變紅的地方（紅色預警剛畫出來）。
        燈籠、紅地板一直都是紅的，不會算進去。world = 角色在地圖上的位置（像素，鏡頭位移累計）"""
        red, purp, hsv = _colors(frame)
        self._pm = None
        core = lantern_core(hsv)
        gray = hsv[:, :, 2]
        H, W = red.shape
        base = None
        pbase = None
        pcore = None
        if world is not None:
            self._crowd(gray, now, world, lc)
            for t, r0, w0, c0, _g, p0 in self.hist:
                if not (0.35 <= now - t <= HIST_SEC):
                    continue
                # 同一塊地面：現在畫面 p ↔ 過去畫面 p + (world_now - world_then)
                sx = int(round((world[0] - w0[0]) / DS))
                sy = int(round((world[1] - w0[1]) / DS))
                if abs(sx) >= W // 2 or abs(sy) >= H // 2:
                    continue
                al = np.full_like(r0, 999)
                ys0, ys1 = max(0, -sy), min(H, H - sy)
                xs0, xs1 = max(0, -sx), min(W, W - sx)
                al[ys0:ys1, xs0:xs1] = r0[ys0 + sy:ys1 + sy, xs0 + sx:xs1 + sx]
                base = al if base is None else np.minimum(base, al)
                ap = np.full_like(p0, 999)
                ap[ys0:ys1, xs0:xs1] = p0[ys0 + sy:ys1 + sy, xs0 + sx:xs1 + sx]
                pbase = ap if pbase is None else np.minimum(pbase, ap)
                ac = np.zeros_like(c0)
                ac[ys0:ys1, xs0:xs1] = c0[ys0 + sy:ys1 + sy, xs0 + sx:xs1 + sx]
                pcore = ac if pcore is None else np.maximum(pcore, ac)
            if not self.hist or now - self.hist[-1][0] >= 0.15:
                self.hist.append((now, red, world, core, gray, purp))
            self.hist = [h for h in self.hist if now - h[0] <= HIST_SEC + 0.5]
        if base is None:
            return np.zeros_like(red, dtype=np.uint8)
        h, sat = hsv[:, :, 0], hsv[:, :, 1]
        hue_ok = (h <= 7) | (h >= 150)
        valid = base < 999
        diff = red - base
        # 整個畫面一起變亮變暗（技能閃光、天色）→ 扣掉整體的變化
        if valid.any():
            diff = diff - int(np.median(diff[valid]))
        m = (diff >= NEW_RED) & hue_ok & (sat >= 35) & valid
        # 紅色預警畫在草地上會偏成橘紅（色相 8~18，例如「哥布靈王座」整片斜的紅色長條）：
        # 上面的條件只抓得到一小半。草地上的要更紅（差 35 以上）、夠飽和、又不是很亮的火光才算
        v = hsv[:, :, 2]
        m |= (diff >= GRASS_RED) & (h >= 8) & (h <= 18) & (sat >= 90) & (v >= 110) & (v <= 225) & valid
        if pcore is not None:
            pcore = cv2.dilate(pcore, np.ones((3, 3), np.uint8))
        cen = (lc[0] / DS, lc[1] / DS) if lc is not None else (W / 2, H / 2)
        m &= lantern_mask(hsv, pcore, cen) == 0     # 燈籠的光會忽明忽暗，不算
        m = m.astype(np.uint8)
        if self.purple_on and pbase is not None:
            # 紫色預警：藍多、紅次之、綠最少（色相 121~156）。自己的閃電是藍白色（綠比紅多）、傷害數字是橘紅色，都不會算進來
            pd = purp - pbase
            if valid.any():
                pd = pd - int(np.median(pd[valid]))
            strong = ((pd >= NEW_PURPLE) & (h >= 121) & (h <= 156) & (sat >= 28) & (v >= 55) & valid).astype(np.uint8)
            if int(strong.sum()) >= 40:
                pm = fill_rings(strong, pd, valid)
                self._pm = pm
                m |= pm
        return m

    def _crowd(self, gray, now, world, lc):
        """怪物多不多：跟 0.25~0.8 秒前同一塊地面比，有東西在動的地方（怪物走動、打中怪的特效）。
        地圖本身不會動，所以剩下來的大多是怪物。存在 self.dyn（縮小後 0/1）"""
        self.dyn = None
        ref = None
        for h in reversed(self.hist):
            if 0.25 <= now - h[0] <= 0.8:
                ref = h
                break
        if ref is None:
            return
        H, W = gray.shape
        sx = int(round((world[0] - ref[2][0]) / DS))
        sy = int(round((world[1] - ref[2][1]) / DS))
        if abs(sx) >= W // 3 or abs(sy) >= H // 3:
            return
        g0 = ref[4]
        al = np.zeros_like(g0)
        ok = np.zeros(g0.shape, np.uint8)
        ys0, ys1 = max(0, -sy), min(H, H - sy)
        xs0, xs1 = max(0, -sx), min(W, W - sx)
        al[ys0:ys1, xs0:xs1] = g0[ys0 + sy:ys1 + sy, xs0 + sx:xs1 + sx]
        ok[ys0:ys1, xs0:xs1] = 1
        d = cv2.absdiff(cv2.GaussianBlur(gray, (3, 3), 0), cv2.GaussianBlur(al, (3, 3), 0))
        m = ((d > 28) & (ok > 0)).astype(np.uint8)
        m[:int(H * 0.13), :int(W * 0.36)] = 0
        m[:int(H * 0.24), int(W * 0.25):int(W * 0.76)] = 0
        m[:int(H * 0.31), int(W * 0.80):] = 0
        m[int(H * 0.82):, int(W * 0.30):int(W * 0.70)] = 0
        cx, cy = (lc[0] / DS, lc[1] / DS) if lc is not None else (W / 2, H / 2)
        cv2.circle(m, (int(cx), int(cy)), int(45 / DS), 0, -1)     # 角色自己
        self.dyn = m
        self.dyn_c = (cx, cy)

    def crowd_dir(self, v, r0=60, r1=300):
        """方向 v 那一側（±30 度、60~300 像素）有多少東西在動：0~1"""
        m = getattr(self, "dyn", None)
        if m is None:
            return 0.0
        H, W = m.shape
        cx, cy = self.dyn_c
        tot = hit = 0
        for rr in range(int(r0 / DS), int(r1 / DS), 3):
            for da in (-0.5, -0.25, 0.0, 0.25, 0.5):
                a = math.atan2(v[1], v[0]) + da
                x, y = int(cx + math.cos(a) * rr), int(cy + math.sin(a) * rr)
                if 0 <= x < W and 0 <= y < H:
                    tot += 1
                    hit += int(m[y, x])
        return hit / tot if tot else 0.0

    def crowd_level(self):
        m = getattr(self, "dyn", None)
        if m is None:
            return None
        return float(np.mean([self.crowd_dir((math.cos(a), math.sin(a)))
                              for a in np.linspace(0, 2 * math.pi, 8, endpoint=False)]))

    def update(self, frame, now, world=None, lc=None):
        m = danger_mask(frame, extra=self._new_red(frame, now, world, lc))
        if self.boss is not None:       # 頭目身體周圍：貼身就要閃開（牠的近戰、跳躍都打這一圈）
            m = m.copy()
            cv2.circle(m, (int(self.boss[0] / DS), int(self.boss[1] / DS)), int(BOSS_R / DS), 1, -1)
        self.mask = m
        self.mask_t = now
        pm = getattr(self, "_pm", None)
        self.purple = (m & pm) if pm is not None else None      # 太小的紫色塊（怪物、特效）已經被濾掉
        if self.purple is not None and int(self.purple.sum()) >= PURPLE_MIN:
            self.purple_t = now
        return self.mask

    def purple_near(self, lc, rad=120):
        """角色附近的預警是不是紫色的（薩滿的範圍技）"""
        if self.purple is None:
            return False
        return _disk_hit(self.purple, lc[0] / DS, lc[1] / DS, rad / DS) > 0.04

    def danger_frac(self):
        return float(self.mask.mean()) if self.mask is not None else 0.0

    def in_danger(self, lc):
        if self.mask is None:
            return False
        # 角色自己的圖、腳下的白圈不會是紅色 → 看角色周圍一圈
        ring = _disk_hit(self.mask, lc[0] / DS, lc[1] / DS, CHAR_R * 1.5 / DS, CHAR_R * 0.6 / DS)
        if ring > 0.2:
            return True
        if self.sens:
            # 單挑時頭目的預警常常是「從角色腳邊開始」的一條（頭目就站在角色身上往外衝），
            # 周圍一圈只蓋到一小角，但照樣會被打中 → 預警碰到角色附近就算
            return ring > SENS_RING or _disk_hit(self.mask, lc[0] / DS, lc[1] / DS, CHAR_R * 2.0 / DS) > SENS_NEAR
        return False

    def _axis(self, lc, rad=170):
        """角色附近的預警是不是長條形：是 → 回傳長條的方向（單位向量），不是 → None"""
        H, W = self.mask.shape
        cx, cy, r = lc[0] / DS, lc[1] / DS, rad / DS
        x0, x1, y0, y1 = max(0, int(cx - r)), min(W, int(cx + r) + 1), max(0, int(cy - r)), min(H, int(cy + r) + 1)
        ys, xs = np.nonzero(self.mask[y0:y1, x0:x1])
        if len(xs) < 12:
            return None
        pts = np.stack([xs, ys], 1).astype(np.float32)
        pts -= pts.mean(0)
        w, v = np.linalg.eigh(np.cov(pts.T))
        if w[1] < 1e-6 or w[0] / w[1] > 0.3:        # 不夠細長（圓圈、一大片）→ 不算
            return None
        return float(v[0, 1]), float(v[1, 1])

    def escape(self, lc, now, wall_ok=None, prefer=None):
        """站在預警範圍裡 → 找最近的安全點，回傳 (方向, 距離像素)；不在裡面回傳 None。
        wall_ok(dir, dist_px) → False 表示小地圖說那邊是牆。prefer = 原本想走的方向（同距離時優先）"""
        if self.mask is None or not self.in_danger(lc):
            self.dir = None
            return None
        # 剛決定的方向持續一下，避免左右抖
        if self.dir is not None and now < self.until:
            return self.dir
        cx, cy = lc[0] / DS, lc[1] / DS
        axis = self._axis(lc) if self.sens else None
        best = None
        # 單挑時先找「離預警有一段距離」的安全點（預警畫的範圍常比實際打到的小一點）；找不到再照平常的標準。
        # 最後再用小一點的安全圈找一次：整排斜線、交叉成格子的預警，空隙只比角色寬一點，
        # 照平常的標準會找不到（或要跑很遠才有），其實站到最近的空隙正中間就躲得掉
        radii = [CHAR_R * SENS_CLEAR / DS, CHAR_R / DS] if self.sens else [CHAR_R / DS]
        radii.append(CHAR_R * GAP_R / DS)
        for ri, r in enumerate(radii):
            small = ri == len(radii) - 1
            found = None
            for k in range(DIRS):
                a = 2 * math.pi * k / DIRS
                dx, dy = math.cos(a), math.sin(a)
                for step in range(2, 80, 2):        # 縮小後 2 格 = 8 像素
                    fx, fy = cx + dx * step, cy + dy * step
                    frac = _disk_hit(self.mask, fx, fy, r)
                    if frac >= 1.0 and not (0 <= fx < self.mask.shape[1] and 0 <= fy < self.mask.shape[0]):
                        break
                    if frac <= 0.03:
                        dist = step * DS
                        score = dist
                        if prefer is not None:
                            score -= 25 * (dx * prefer[0] + dy * prefer[1])
                        if axis is not None:        # 長條形的預警：橫著走出去，不要沿著長條跑
                            score += 45 * abs(dx * axis[0] + dy * axis[1])
                        if wall_ok is not None and not wall_ok((dx, dy), dist):
                            score += 400
                        if found is None or score < found[0]:
                            found = (score, (dx, dy), dist)
                        break
            if found is not None and (best is None or not small or found[2] <= best[2] - GAP_GAIN):
                best = found
            if best is not None and best[2] <= GAP_FAR:
                break
        if best is None:
            return None
        self.dir = (best[1], best[2])
        self.until = now + 0.35
        self.stats["dodge"] += 1
        return self.dir

    def veto(self, d, lc, ahead=90):
        """原本要走的方向 d：前方 ahead 像素內會踩進預警範圍 → 轉到最接近、不會踩進去的方向"""
        if self.mask is None or d is None:
            return d
        cx, cy, r = lc[0] / DS, lc[1] / DS, CHAR_R / DS * 0.8

        def bad(v):
            for s in (ahead * 0.4, ahead * 0.7, ahead):
                if _disk_hit(self.mask, cx + v[0] * s / DS, cy + v[1] * s / DS, r) > 0.15:
                    return True
            return False
        if not bad(d):
            return d
        base = math.atan2(d[1], d[0])
        for off in (20, -20, 40, -40, 60, -60, 90, -90, 120, -120, 150, -150, 180):
            a = base + math.radians(off)
            v = (math.cos(a), math.sin(a))
            if not bad(v):
                return v
        return d

    def _ahead_bad(self, v, lc, now, ahead=110):
        if self.mask is None or now - self.mask_t > 0.6:
            return 0.0
        cx, cy, r = lc[0] / DS, lc[1] / DS, CHAR_R / DS * 0.8
        return max(_disk_hit(self.mask, cx + v[0] * s_ / DS, cy + v[1] * s_ / DS, r)
                   for s_ in (ahead * 0.4, ahead * 0.7, ahead))

    def kite(self, lc, now, cur, world, free=None, arena=None):
        """頭目戰走位：一直移動（站著不動最容易被打中），往空曠的地方繞圈；
        前面快撞牆、會踩進預警、或卡住了就換方向。free(v) → 0~1，小地圖上那個方向有多空曠。
        arena = (往場地中央的方向, 離中央多遠 0~1)：在圍牆場地裡越靠近牆越要往中央走
        （怪都在場地裡面，光看「哪邊怪少」會一路被擠到牆邊、角落，然後被圍死）"""
        st = self.__dict__.setdefault("_k", {"dir": None, "next": 0, "pos": []})
        st["pos"].append((now, world))
        st["pos"] = [p for p in st["pos"] if now - p[0] <= 1.3]
        stuck = len(st["pos"]) >= 4 and now - st["pos"][0][0] > 1.0 and \
            math.hypot(world[0] - st["pos"][0][1][0], world[1] - st["pos"][0][1][1]) < 12
        kd = st["dir"]
        if kd is not None and now < st.get("hold", 0):
            return kd                                 # 剛從卡住的地方退出來：這一小段不改方向
        if stuck and kd is not None:
            self.block_dir(kd, now, 4.0)
        bu, bnear = None, 0.0
        if self.boss is not None:       # 頭目在附近：往遠離頭目的方向（越近越重要）
            bx, by = self.boss[0] - lc[0], self.boss[1] - lc[1]
            bd = math.hypot(bx, by)
            if bd < BOSS_FAR:
                bu = (bx / bd, by / bd) if bd > 1 else (0.0, -1.0)
                bnear = 1.0 - bd / BOSS_FAR
        need = kd is None or now >= st["next"] or stuck or self._ahead_bad(kd, lc, now) > 0.15 \
            or (free is not None and free(kd) < 0.45) or self.crowd_dir(kd) > 0.35 \
            or (bu is not None and now >= st.get("boss_next", 0)
                and kd[0] * bu[0] + kd[1] * bu[1] > -0.3)
        aw = 0.0
        if arena is not None:
            aw = min(1.0, max(0.0, (arena[1] - ARENA_IN) / (ARENA_EDGE - ARENA_IN)))
            # 已經靠近牆了還在往牆那邊走 → 馬上換方向
            if kd is not None and arena[1] >= 0.7 and kd[0] * arena[0][0] + kd[1] * arena[0][1] < -0.2:
                need = True
        if kd is not None and self.blocked_dir(kd, now):
            need = True
        if not need:
            return kd
        best = None
        base = kd or cur
        for k in range(16):
            a = 2 * math.pi * k / 16
            v = (math.cos(a), math.sin(a))
            sc = 0.0
            if free is not None:
                sc += 2.0 * free(v)
            sc -= 3.0 * self._ahead_bad(v, lc, now)
            sc -= 2.5 * self.crowd_dir(v)          # 怪物多的那一側不要去
            if self.blocked_dir(v, now):             # 剛剛卡住的方向：樹、岩石那一側沒有怪，看起來最「空曠」，
                sc -= 5.0                            # 不擋掉的話會一直往同一個地方撞（頭目就在旁邊打）
            if aw > 0:                               # 圍牆場地：越靠牆越要往中央
                sc += ARENA_PULL * aw * (v[0] * arena[0][0] + v[1] * arena[0][1])
            if bu is not None:                       # 遠離頭目（牠會追，繞小圈等於讓牠抄近路）
                sc -= BOSS_W * (0.4 + bnear) * (v[0] * bu[0] + v[1] * bu[1])
            if base is not None:
                dot = v[0] * base[0] + v[1] * base[1]
                # 繞圈：偏好轉 60~120 度的方向；卡住了就偏好往回走；頭目在附近時不刻意轉彎
                if stuck:
                    sc += -0.6 * dot
                elif bu is None:
                    sc += 0.5 * (1 - abs(dot - 0.2))
            sc += np.random.uniform(0, 0.3)
            if best is None or sc > best[0]:
                best = (sc, v)
        st["dir"] = best[1]
        st["next"] = now + np.random.uniform(1.2, 2.5)
        st["boss_next"] = now + 0.3
        if stuck:
            st["pos"] = []
        return st["dir"]

    def block_dir(self, v, now, sec=6.0, wide=False):
        """剛剛往 v 這個方向走，結果卡住沒動 → 接下來幾秒不要再選這個方向附近
        （左右 50 度；wide = 同一個地方又卡住了，放寬到左右 80 度）"""
        if v is None:
            return
        m = math.hypot(v[0], v[1])
        if m < 1e-6:
            return
        self.blocked = [b for b in self.blocked if b[1] > now][-7:]
        self.blocked.append(((v[0] / m, v[1] / m), now + sec, 0.17 if wide else 0.64))

    def retreat(self, v, now, sec=1.2):
        """卡住了：先照 v（通常是剛剛那個方向的反方向，也就是來的路）走一小段，離開卡住的地方再說"""
        if v is None or math.hypot(v[0], v[1]) < 1e-6:
            return
        m = math.hypot(v[0], v[1])
        st = self.__dict__.setdefault("_k", {"dir": None, "next": 0, "pos": []})
        st["dir"], st["next"], st["pos"] = (v[0] / m, v[1] / m), now + sec, []
        st["hold"] = now + sec

    def blocked_dir(self, v, now):
        """v 這個方向是不是剛剛才卡住過（左右 50 度以內都算）"""
        return any(u > now and v[0] * b[0] + v[1] * b[1] > c for b, u, c in self.blocked)

    def reset_kite(self):
        self.__dict__.pop("_k", None)

    def debug_image(self, frame, lc, d=None):
        img = frame.copy()
        if self.mask is not None:
            big = cv2.resize(self.mask, (frame.shape[1], frame.shape[0]), interpolation=cv2.INTER_NEAREST)
            ov = img.copy()
            ov[big > 0] = (0, 255, 0)
            img = cv2.addWeighted(img, 0.6, ov, 0.4, 0)
        cv2.circle(img, (int(lc[0]), int(lc[1])), CHAR_R, (0, 255, 255), 2)
        if self.boss is not None:
            cv2.circle(img, (int(self.boss[0]), int(self.boss[1])), BOSS_R, (255, 255, 0), 3)
            cv2.putText(img, "BOSS", (int(self.boss[0]) - 30, int(self.boss[1]) - BOSS_R - 8),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 0), 2)
        if d is not None:
            cv2.arrowedLine(img, (int(lc[0]), int(lc[1])),
                            (int(lc[0] + d[0] * 80), int(lc[1] + d[1] * 80)), (255, 0, 255), 3)
        return img


def boss_bar(frame):
    """畫面上方中間有沒有頭目／MVP 的血條。
    血條從固定位置（畫面寬 26.7% 左右）開始往右填滿，扣血從右邊減少。
    只看「那個位置有一段紅／橘色」會被飄過去的傷害數字、火焰、地上的紅色預警騙到，
    所以還要看血條的外框：紅／橘色那一段的正下方，有一條橫跨整條血條的淺灰色細線"""
    H, W = frame.shape[:2]
    y0, x0 = int(H * 0.17), int(W * 0.25)
    k = W / 1264.0
    extra = 2 + int(round(10 * k))                # 外框在血條下面幾個像素
    band = frame[y0:int(H * 0.25) + extra, x0:int(W * 0.75)].astype(np.int16)
    b, g, r = band[:, :, 0], band[:, :, 1], band[:, :, 2]
    red = ((r > 120) & (r - g > 60) & (r - b > 50)).astype(np.int8)
    mx, mn = np.maximum(np.maximum(r, g), b), np.minimum(np.minimum(r, g), b)
    light = (mn > 125) & (mx - mn < 50)
    lo, hi = int(W * 0.255) - x0, int(W * 0.29) - x0
    need = max(12, int(W * 0.015))
    span = int(W * 0.40)                          # 血條全長約 47% 畫面寬
    n = red.shape[0] - extra
    line_ok = {}
    for yi in range(n):
        row = red[yi]
        d = np.diff(np.concatenate(([0], row, [0])))
        st, en = np.where(d == 1)[0], np.where(d == -1)[0]
        for a_, e_ in zip(st, en):
            if lo <= a_ <= hi and e_ - a_ >= need:
                a_ = int(a_)
                for q in range(yi + 1, yi + 1 + extra):
                    key = (q, a_ // 4)
                    if key not in line_ok:
                        line_ok[key] = light[q, a_:a_ + span].mean() >= 0.7
                    if line_ok[key]:
                        return True
                break
    return False


# =====================================================================
#  斐揚洞穴「月夜貓」的鐘：找鐘底下的圓盤（要站進去的地方）
# =====================================================================
# 鐘不管是蓋著（金色的鐘坐在圓盤上）還是打開（鐘吊到上面、露出圓盤），地上都有同一個
# 卡其色的橢圓圓盤（邊框＋一圈虛線）。用「邊緣的梯度方向投票找橢圓圓心」來找：
# 每個卡其色邊緣點沿著自己的梯度方向、往固定半徑的地方投一票，真的圓盤會有幾百票投在同一點；
# 只露出一小段弧（圓盤大半在畫面外、或被介面擋住）也找得到，圓心可以在畫面外。
BELL_A, BELL_B = 136.0, 111.0      # 圓盤半徑（橫、直），單位是 1264 寬畫面的像素（視野拉到最遠時）
BELL_SCALES = (0.95, 1.0, 1.05)
BELL_SCALES_WIDE = (0.85, 0.95, 1.05, 1.18, 1.32, 1.5, 1.7)   # 視野沒拉到最遠的人：圓盤比較大
_BELL_VALID = {}


def _bell_valid(H, W):
    """介面以外的區域（1 = 可以看）"""
    v = _BELL_VALID.get((H, W))
    if v is None:
        v = np.ones((H, W), np.uint8)
        v[:int(H * 0.125), :int(W * 0.345)] = 0                      # 頭像、HP
        v[:int(H * 0.065), int(W * 0.44):int(W * 0.56)] = 0          # 計時
        v[int(H * 0.065):int(H * 0.105), int(W * 0.38):int(W * 0.62)] = 0   # 擊殺數、金幣
        v[int(H * 0.155):int(H * 0.23), int(W * 0.26):int(W * 0.74)] = 0    # 頭目名字、血條
        v[:int(H * 0.30), int(W * 0.805):] = 0                       # 小地圖
        v[int(H * 0.80):, int(W * 0.33):int(W * 0.67)] = 0           # 道具欄、技能欄
        v = cv2.erode(v, np.ones((7, 7), np.uint8))
        if len(_BELL_VALID) > 4:
            _BELL_VALID.clear()
        _BELL_VALID[(H, W)] = v
    return v


def _ellipse_votes(xs, ys, gxv, gyv, a, b, pol, pad, q, Wq, Hq):
    """每個邊緣點沿梯度方向推回橢圓圓心（pol=1：裡面比較亮），回傳 (圓心 x, 圓心 y, 投票用的格子編號)"""
    px = a * a * gxv
    py = b * b * gyv
    s = np.sqrt((px / a) ** 2 + (py / b) ** 2) + 1e-6
    cx = xs + pol * px / s
    cy = ys + pol * py / s
    ix = ((cx + pad[0]) / q).astype(np.int32)
    iy = ((cy + pad[1]) / q).astype(np.int32)
    ok = (ix >= 0) & (ix < Wq) & (iy >= 0) & (iy < Hq)
    return cx, cy, iy[ok] * Wq + ix[ok]


def bell_discs(frame, scales=BELL_SCALES, max_n=2, mag_thr=14.0, pad_frac=0.28, q=2, max_edges=60000):
    """找鐘底下的圓盤。回傳 list（最多 max_n 個，票數多的在前面），每個是 dict：
    x, y = 圓盤中心（畫面座標，可能在畫面外）、votes = 票數、ratio = 比背景突出幾倍、
    cover = 看得到的那段圓周有多少比例有票、vis = 圓周有幾分之幾看得到、scale = 大小比例"""
    H, W = frame.shape[:2]
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    km = cv2.inRange(hsv, (10, 25, 30), (36, 255, 255))                 # 卡其／金色
    base = cv2.bitwise_and(cv2.min(frame[:, :, 1], frame[:, :, 2]), km)   # min(G,R)：卡其色亮、紅和黑都暗
    g = cv2.GaussianBlur(base, (5, 5), 0)
    gx = cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3)
    mag = cv2.magnitude(gx, gy)
    v = _bell_valid(H, W)
    ys, xs = np.nonzero((mag > mag_thr) & (v > 0))
    n = len(xs)
    if n < 80:
        return []
    wt = 1.0
    if n > max_edges:                      # 邊太多（比較亮的地圖）→ 抽樣，票數再乘回來
        step = int(math.ceil(n / float(max_edges)))
        ys, xs = ys[::step], xs[::step]
        wt = float(step)
    gxv, gyv = gx[ys, xs], gy[ys, xs]
    pad = (int(W * pad_frac), int(W * pad_frac))
    Wq, Hq = (W + 2 * pad[0]) // q + 1, (H + 2 * pad[1]) // q + 1
    k = W / 1264.0
    sg = 3.0 / q
    best = None
    for sc in scales:
        acc = np.zeros(Hq * Wq, np.float32)
        cs = []
        for pol, dr in ((1.0, 0.0), (-1.0, -6.0)):       # 邊框外緣（裡面亮）、邊框內緣（裡面暗，半徑小一點）
            cx, cy, idx = _ellipse_votes(xs, ys, gxv, gyv, (BELL_A * sc + dr) * k, (BELL_B * sc + dr) * k,
                                         pol, pad, q, Wq, Hq)
            acc += np.bincount(idx, minlength=Hq * Wq)
            cs.append((cx, cy))
        acc = cv2.GaussianBlur(acc.reshape(Hq, Wq), (0, 0), sg) * (2 * math.pi * sg * sg) * wt
        mx = float(acc.max())
        if best is None or mx > best[0]:
            best = (mx, sc, acc, cs)
    mx, sc, acc, cs = best
    inner = acc[pad[1] // q:(pad[1] + H) // q:3, pad[0] // q:(pad[0] + W) // q:3].ravel()
    kth = int(len(inner) * 0.99)
    bg = max(float(np.partition(inner, kth)[kth]), 1e-3)
    a, b = BELL_A * sc * k, BELL_B * sc * k
    ang = (np.arange(36) + 0.5) / 36 * 2 * math.pi - math.pi
    out = []
    for _ in range(max_n):
        _, pk, _, loc = cv2.minMaxLoc(acc)
        if pk <= 0:
            break
        X = loc[0] * q - pad[0] + q / 2.0
        Y = loc[1] * q - pad[1] + q / 2.0
        # 這個圓心的票來自圓周的哪些角度：真的圓盤，看得到的那段圓周幾乎每個方向都有票
        sel = np.zeros(len(xs), bool)
        for cx, cy in cs:
            sel |= (np.abs(cx - X) < 7) & (np.abs(cy - Y) < 7)
        th = np.arctan2((ys[sel] - Y) / b, (xs[sel] - X) / a)
        hist = np.bincount(((th + math.pi) / (2 * math.pi) * 36).astype(np.int32) % 36, minlength=36)
        ex = np.rint(X + a * np.cos(ang)).astype(np.int32)
        ey = np.rint(Y + b * np.sin(ang)).astype(np.int32)
        vis = (ex >= 0) & (ex < W) & (ey >= 0) & (ey < H)
        vis[vis] = v[ey[vis], ex[vis]] > 0
        nvis = int(vis.sum())
        cover = float(((hist >= max(1.0, 3.0 / wt)) & vis).sum()) / max(nvis, 1)
        out.append({"x": float(X), "y": float(Y), "votes": float(pk), "ratio": float(pk) / bg,
                    "cover": cover, "vis": nvis / 36.0, "scale": sc, "a": a, "b": b})
        # 把這個圓心附近清掉，再找下一個
        cv2.ellipse(acc, (loc[0], loc[1]), (int(a * 1.3 / q), int(b * 1.3 / q)), 0, 0, 360, 0.0, -1)
    return out


def bell_ok(d, strong=False):
    """bell_discs 找到的這個夠不夠像鐘的圓盤。strong：沒看到提示字時用，標準比較高"""
    if d is None:
        return False
    if strong:
        return d["ratio"] >= 9.0 and d["votes"] >= 320 and d["cover"] >= 0.7 and d["vis"] >= 0.4
    if d["vis"] < 0.09:
        return False
    return d["ratio"] >= 5.2 and d["votes"] >= 120 and d["cover"] >= 0.6


def red_ring_center(frame, ks=(1.6, 2.0, 2.4, 2.8, 3.2, 3.6, 4.0, 4.4), scale=1.0, mag_thr=10.0):
    """鐘快要響的時候，會有一個很大的紅圈以鐘為圓心往內縮。只看得到紅圈的一段弧也可以推出圓心
    （= 鐘的位置，可以在畫面外很遠）。回傳 (x, y, 票數, 突出倍數) 或 None。
    ks = 紅圈半徑是圓盤的幾倍（一直在縮，所以幾種都試）"""
    H0, W0 = frame.shape[:2]
    small = cv2.resize(frame, (W0 // 2, H0 // 2), interpolation=cv2.INTER_AREA)
    H, W = small.shape[:2]
    b, g, r = [small[:, :, i].astype(np.int16) for i in range(3)]
    red = np.clip(r - np.maximum(g, b), 0, 255).astype(np.uint8)
    gm = cv2.GaussianBlur(red, (3, 3), 0)
    gx = cv2.Sobel(gm, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gm, cv2.CV_32F, 0, 1, ksize=3)
    mag = cv2.magnitude(gx, gy)
    v = cv2.resize(_bell_valid(H0, W0), (W, H), interpolation=cv2.INTER_NEAREST)
    ys, xs = np.nonzero((mag > mag_thr) & (v > 0))
    if len(xs) < 150:
        return None
    if len(xs) > 40000:
        st = int(math.ceil(len(xs) / 40000.0))
        ys, xs = ys[::st], xs[::st]
    gxv, gyv = gx[ys, xs], gy[ys, xs]
    q = 4
    pad = (W, H)                                 # 圓心可以在畫面外一整個畫面遠
    Wq, Hq = (W + 2 * pad[0]) // q + 1, (H + 2 * pad[1]) // q + 1
    k = W0 / 1264.0 / 2.0 * scale
    best = None
    for kk in ks:
        acc = np.zeros(Hq * Wq, np.float32)
        for pol in (1.0, -1.0):
            _, _, idx = _ellipse_votes(xs, ys, gxv, gyv, BELL_A * kk * k, BELL_B * kk * k, pol, pad, q, Wq, Hq)
            acc += np.bincount(idx, minlength=Hq * Wq)
        acc = cv2.GaussianBlur(acc.reshape(Hq, Wq), (0, 0), 1.5)
        _, mx, _, loc = cv2.minMaxLoc(acc)
        if best is None or mx > best[2]:
            sub = acc[::3, ::3].ravel()
            kth = int(len(sub) * 0.995)
            bg = max(float(np.partition(sub, kth)[kth]), 1e-3)
            best = ((loc[0] * q - pad[0] + q / 2.0) * 2, (loc[1] * q - pad[1] + q / 2.0) * 2, float(mx), float(mx) / bg)
    return best
