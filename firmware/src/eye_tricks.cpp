#include "eye_tricks.h"

#include <ctype.h>
#include <initializer_list>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

// A copy of web/face.js: the math, the distance fields, the scene painter and every trick, in the same order and
// with the same numbers. The comments there say why; here they only say what differs.

namespace tricks {
namespace {

constexpr int W = kScreenW;
constexpr int H = kScreenH;
constexpr float kPi = 3.14159265358979f;

// 5x7 glyphs, ASCII 32..95; 7 row bytes each, bit 4 = leftmost. '@' is a heart. Same table as web/face.js.
const uint8_t kFont[64][7] = {
    {0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00},  // ' '
    {0x04, 0x04, 0x04, 0x04, 0x04, 0x00, 0x04},  // '!'
    {0x0e, 0x11, 0x01, 0x02, 0x04, 0x00, 0x04},  // '"' (unused)
    {0x0a, 0x0a, 0x1f, 0x0a, 0x1f, 0x0a, 0x0a},  // '#'
    {0x04, 0x0f, 0x14, 0x0e, 0x05, 0x1e, 0x04},  // '$'
    {0x18, 0x19, 0x02, 0x04, 0x08, 0x13, 0x03},  // '%'
    {0x0c, 0x12, 0x14, 0x08, 0x15, 0x12, 0x0d},  // '&'
    {0x04, 0x04, 0x08, 0x00, 0x00, 0x00, 0x00},  // "'"
    {0x02, 0x04, 0x08, 0x08, 0x08, 0x04, 0x02},  // '('
    {0x08, 0x04, 0x02, 0x02, 0x02, 0x04, 0x08},  // ')'
    {0x00, 0x15, 0x0e, 0x1f, 0x0e, 0x15, 0x00},  // '*'
    {0x00, 0x04, 0x04, 0x1f, 0x04, 0x04, 0x00},  // '+'
    {0x00, 0x00, 0x00, 0x00, 0x0c, 0x04, 0x08},  // ','
    {0x00, 0x00, 0x00, 0x1f, 0x00, 0x00, 0x00},  // '-'
    {0x00, 0x00, 0x00, 0x00, 0x00, 0x0c, 0x0c},  // '.'
    {0x00, 0x01, 0x02, 0x04, 0x08, 0x10, 0x00},  // '/'
    {0x0e, 0x11, 0x13, 0x15, 0x19, 0x11, 0x0e},  // '0'
    {0x04, 0x0c, 0x04, 0x04, 0x04, 0x04, 0x0e},  // '1'
    {0x0e, 0x11, 0x01, 0x02, 0x04, 0x08, 0x1f},  // '2'
    {0x1f, 0x02, 0x04, 0x02, 0x01, 0x11, 0x0e},  // '3'
    {0x02, 0x06, 0x0a, 0x12, 0x1f, 0x02, 0x02},  // '4'
    {0x1f, 0x10, 0x1e, 0x01, 0x01, 0x11, 0x0e},  // '5'
    {0x06, 0x08, 0x10, 0x1e, 0x11, 0x11, 0x0e},  // '6'
    {0x1f, 0x01, 0x02, 0x04, 0x08, 0x08, 0x08},  // '7'
    {0x0e, 0x11, 0x11, 0x0e, 0x11, 0x11, 0x0e},  // '8'
    {0x0e, 0x11, 0x11, 0x0f, 0x01, 0x02, 0x0c},  // '9'
    {0x00, 0x0c, 0x0c, 0x00, 0x0c, 0x0c, 0x00},  // ':'
    {0x0e, 0x11, 0x01, 0x02, 0x04, 0x00, 0x04},  // ';' (unused)
    {0x02, 0x04, 0x08, 0x10, 0x08, 0x04, 0x02},  // '<'
    {0x00, 0x00, 0x1f, 0x00, 0x1f, 0x00, 0x00},  // '='
    {0x08, 0x04, 0x02, 0x01, 0x02, 0x04, 0x08},  // '>'
    {0x0e, 0x11, 0x01, 0x02, 0x04, 0x00, 0x04},  // '?'
    {0x00, 0x0a, 0x1f, 0x1f, 0x0e, 0x04, 0x00},  // '@'
    {0x0e, 0x11, 0x11, 0x1f, 0x11, 0x11, 0x11},  // 'A'
    {0x1e, 0x11, 0x11, 0x1e, 0x11, 0x11, 0x1e},  // 'B'
    {0x0e, 0x11, 0x10, 0x10, 0x10, 0x11, 0x0e},  // 'C'
    {0x1e, 0x11, 0x11, 0x11, 0x11, 0x11, 0x1e},  // 'D'
    {0x1f, 0x10, 0x10, 0x1e, 0x10, 0x10, 0x1f},  // 'E'
    {0x1f, 0x10, 0x10, 0x1e, 0x10, 0x10, 0x10},  // 'F'
    {0x0e, 0x11, 0x10, 0x17, 0x11, 0x11, 0x0f},  // 'G'
    {0x11, 0x11, 0x11, 0x1f, 0x11, 0x11, 0x11},  // 'H'
    {0x0e, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0e},  // 'I'
    {0x07, 0x02, 0x02, 0x02, 0x02, 0x12, 0x0c},  // 'J'
    {0x11, 0x12, 0x14, 0x18, 0x14, 0x12, 0x11},  // 'K'
    {0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x1f},  // 'L'
    {0x11, 0x1b, 0x15, 0x15, 0x11, 0x11, 0x11},  // 'M'
    {0x11, 0x11, 0x19, 0x15, 0x13, 0x11, 0x11},  // 'N'
    {0x0e, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0e},  // 'O'
    {0x1e, 0x11, 0x11, 0x1e, 0x10, 0x10, 0x10},  // 'P'
    {0x0e, 0x11, 0x11, 0x11, 0x15, 0x12, 0x0d},  // 'Q'
    {0x1e, 0x11, 0x11, 0x1e, 0x14, 0x12, 0x11},  // 'R'
    {0x0f, 0x10, 0x10, 0x0e, 0x01, 0x01, 0x1e},  // 'S'
    {0x1f, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04},  // 'T'
    {0x11, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0e},  // 'U'
    {0x11, 0x11, 0x11, 0x11, 0x11, 0x0a, 0x04},  // 'V'
    {0x11, 0x11, 0x11, 0x15, 0x15, 0x15, 0x0a},  // 'W'
    {0x11, 0x11, 0x0a, 0x04, 0x0a, 0x11, 0x11},  // 'X'
    {0x11, 0x11, 0x0a, 0x04, 0x04, 0x04, 0x04},  // 'Y'
    {0x1f, 0x01, 0x02, 0x04, 0x08, 0x10, 0x1f},  // 'Z'
    {0x0e, 0x11, 0x01, 0x02, 0x04, 0x00, 0x04},  // '[' (unused)
    {0x0e, 0x11, 0x01, 0x02, 0x04, 0x00, 0x04},  // backslash (unused)
    {0x0e, 0x11, 0x01, 0x02, 0x04, 0x00, 0x04},  // ']' (unused)
    {0x0e, 0x11, 0x01, 0x02, 0x04, 0x00, 0x04},  // '^' (unused)
    {0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x1f},  // '_'
};

// ── math ─────────────────────────────────────────────────────────────────────────────────────────────────────────

inline float clampf(float v, float a, float b) { return v < a ? a : v > b ? b : v; }
inline float sat(float v) { return v < 0 ? 0 : v > 1 ? 1 : v; }
inline float lerpf(float a, float b, float t) { return a + (b - a) * t; }
inline float smooth(float t) { t = sat(t); return t * t * (3 - 2 * t); }
inline float easeIn(float t) { t = sat(t); return t * t * t; }
inline float easeInOut(float t) { t = sat(t); return t < 0.5f ? 4 * t * t * t : 1 - powf(-2 * t + 2, 3) / 2; }
inline float easeOutBack(float t) { t = sat(t); float u = t - 1; return 1 + 2.70158f * u * u * u + 1.70158f * u * u; }
inline float bump(float t) { return (t <= 0 || t >= 1) ? 0 : sinf(kPi * t); }
inline float sgn(float v) { return v > 0 ? 1.0f : v < 0 ? -1.0f : 0.0f; }
inline float tri(float x) { float f = x + 0.25f - floorf(x + 0.25f); return 1 - 4 * fabsf(f - 0.5f); }
inline float minf(float a, float b) { return a < b ? a : b; }
inline float maxf(float a, float b) { return a > b ? a : b; }

float hash(int32_t n) {
  uint32_t x = static_cast<uint32_t>(n);
  x = (x ^ (x >> 16)) * 0x7feb352du;
  x = (x ^ (x >> 15)) * 0x846ca68bu;
  x ^= x >> 16;
  return static_cast<float>(static_cast<double>(x) / 4294967296.0);
}
float noise(float x, int seed) {
  int i = static_cast<int>(floorf(x));
  float f = x - i;
  return lerpf(hash(i * 131 + seed), hash((i + 1) * 131 + seed), f * f * (3 - 2 * f));
}

// ── distance fields ──────────────────────────────────────────────────────────────────────────────────────────────

float sdBox(float px, float py, float hw, float hh, float r) {
  r = minf(r, minf(hw, hh));
  float qx = fabsf(px) - hw + r, qy = fabsf(py) - hh + r;
  float ox = maxf(qx, 0), oy = maxf(qy, 0);
  return sqrtf(ox * ox + oy * oy) + minf(maxf(qx, qy), 0) - r;
}
inline float sdCircle(float px, float py, float r) { return sqrtf(px * px + py * py) - r; }
float sdSeg(float px, float py, float ax, float ay, float bx, float by, float r) {
  float pax = px - ax, pay = py - ay, bax = bx - ax, bay = by - ay;
  float l = bax * bax + bay * bay;
  float h = sat((pax * bax + pay * bay) / (l > 0 ? l : 1));
  float dx = pax - bax * h, dy = pay - bay * h;
  return sqrtf(dx * dx + dy * dy) - r;
}
float smin(float a, float b, float k) {
  if (k <= 0) return minf(a, b);
  float h = maxf(k - fabsf(a - b), 0) / k;
  return minf(a, b) - h * h * k * 0.25f;
}
float sdPoly(float px, float py, const float* v, int n) {
  float d = (px - v[0]) * (px - v[0]) + (py - v[1]) * (py - v[1]);
  float s = 1;
  for (int i = 0, j = n - 1; i < n; j = i, i++) {
    float ex = v[j * 2] - v[i * 2], ey = v[j * 2 + 1] - v[i * 2 + 1];
    float wx = px - v[i * 2], wy = py - v[i * 2 + 1];
    float h = sat((wx * ex + wy * ey) / (ex * ex + ey * ey));
    float bx = wx - ex * h, by = wy - ey * h;
    d = minf(d, bx * bx + by * by);
    bool c1 = py >= v[i * 2 + 1], c2 = py < v[j * 2 + 1], c3 = ex * wy > ey * wx;
    if ((c1 && c2 && c3) || (!c1 && !c2 && !c3)) s = -s;
  }
  return s * sqrtf(d);
}
float sdHeartUp(float x, float y) {
  x = fabsf(x);
  if (y + x > 1) return sqrtf((x - 0.25f) * (x - 0.25f) + (y - 0.75f) * (y - 0.75f)) - 0.35355339f;
  float a = x * x + (y - 1) * (y - 1);
  float m = 0.5f * maxf(x + y, 0);
  float b = (x - m) * (x - m) + (y - m) * (y - m);
  return sqrtf(minf(a, b)) * sgn(x - y);
}
float sdStar5(float px, float py, float r, float rf) {
  const float k1x = 0.809016994375f, k1y = -0.587785252292f;
  px = fabsf(px);
  float t = maxf(k1x * px + k1y * py, 0);
  px -= 2 * t * k1x; py -= 2 * t * k1y;
  t = maxf(-k1x * px + k1y * py, 0);
  px -= 2 * t * -k1x; py -= 2 * t * k1y;
  px = fabsf(px);
  py -= r;
  float bax = -rf * k1y, bay = rf * k1x - 1;
  float h = clampf((px * bax + py * bay) / (bax * bax + bay * bay), 0, r);
  float dx = px - bax * h, dy = py - bay * h;
  return sqrtf(dx * dx + dy * dy) * sgn(py * bax - px * bay);
}

// One eye, centred on 0,0: lit (<= 0) exactly where face.cpp's inEye lights it.
float sdEye(float x, float y, const EyeGeom& e) {
  float hw = e.w * 0.5f, hh = e.h * 0.5f;
  float u = clampf(x / hw * e.inner, -1, 1);
  float topCut = e.st >= 0 ? e.st * (u + 1) * 0.5f : -e.st * (1 - u) * 0.5f;
  float botCut = e.sb >= 0 ? e.sb * (u + 1) * 0.5f : -e.sb * (1 - u) * 0.5f;
  float yy = y - topCut * (hh - y) / e.h + botCut * (y + hh) / e.h;
  float d = sdBox(x, yy, hw, hh, yy < 0 ? e.rt : e.rb);
  if (e.lid > 0) d = maxf(d, -hh + e.lid - yy);
  if (e.cheek > 0.5f) {
    float ccy = hh + e.w - e.cheek;
    d = maxf(d, e.w - sqrtf(x * x + (y - ccy) * (y - ccy)));
  }
  if (e.wave != 0) d = maxf(d, -hh + e.wave * (1 + sinf(x * 0.42f + e.wavePh)) - y);
  if (e.outline) d = maxf(d, -d - 2);
  return d;
}

// ── objects ──────────────────────────────────────────────────────────────────────────────────────────────────────

const char* const kIcons[] = {"heart", "star", "spiral", "x", "check", "bulb", "note",
                              "sun", "moon", "bolt", "gear", "target", "cloud", "drop"};
constexpr int kIconCount = sizeof(kIcons) / sizeof(kIcons[0]);
const float kBolt[] = {0.18f, -1.0f, -0.55f, 0.12f, -0.08f, 0.12f, -0.25f, 1.0f, 0.55f, -0.2f, 0.08f, -0.2f};
const float kDrop[] = {0, -1.0f, 0.47f, 0.1f, -0.47f, 0.1f};

float sdIcon(int id, float u, float v, float t, float side) {
  switch (id) {
    case 0: {
      float ph = t - floorf(t);
      float beat = 1 + 0.13f * maxf(bump(ph / 0.16f), 0.7f * bump((ph - 0.22f) / 0.16f));
      return sdHeartUp(u / beat * 0.62f, 0.53f - v / beat * 0.62f) / 0.62f * beat;
    }
    case 1: {
      float a = sinf(t * 2.4f) * 0.28f * side, c = cosf(a), s = sinf(a);
      float x = c * u + s * v, y = -s * u + c * v;
      return sdStar5(x, -y + 0.05f, 1.02f, 0.46f);
    }
    case 2: {
      float r = sqrtf(u * u + v * v);
      const float turns = 2.25f, a = 1 / (2 * kPi * turns);
      float spin = fmodf(t * 7 * side, 2 * kPi);
      if (spin > 0) spin -= 2 * kPi;
      float th = atan2f(v, u) + spin;
      float n = maxf(0, roundf((r / a - th) / (2 * kPi)));
      float d = fabsf(r - a * (th + 2 * kPi * n)) - a * kPi * 0.46f;
      return maxf(d, r - 1);
    }
    case 3:
      return minf(sdSeg(u, v, -0.62f, -0.62f, 0.62f, 0.62f, 0.21f), sdSeg(u, v, -0.62f, 0.62f, 0.62f, -0.62f, 0.21f));
    case 4:
      return minf(sdSeg(u, v, -0.68f, 0.0f, -0.22f, 0.46f, 0.2f), sdSeg(u, v, -0.22f, 0.46f, 0.7f, -0.52f, 0.2f));
    case 5: {
      float glass = sdCircle(u, v + 0.24f, 0.6f);
      float base = sdBox(u, v - 0.6f, 0.3f, 0.24f, 0.08f);
      float d = maxf(smin(glass, base, 0.2f), -sdBox(u, v - 0.58f, 0.5f, 0.05f, 0));
      if (t * 2.5f - floorf(t * 2.5f) < 0.6f) {
        for (int k = -2; k <= 2; k++) {
          float ang = -kPi / 2 + k * 0.62f, ca = cosf(ang), sa = sinf(ang);
          d = minf(d, sdSeg(u, v + 0.24f, ca * 0.86f, sa * 0.86f, ca * 1.12f, sa * 1.12f, 0.07f));
        }
      }
      return d;
    }
    case 6: {
      float vv = v + sinf(t * 6.5f) * 0.1f;
      float hx = u + 0.28f, hy = vv - 0.52f, c = cosf(0.4f), s = sinf(0.4f);
      float ex = (c * hx + s * hy) / 1.35f, ey = -s * hx + c * hy;
      float head = sdCircle(ex, ey, 0.3f);
      float stem = sdSeg(u, vv, 0.12f, 0.46f, 0.12f, -0.86f, 0.09f);
      float flag = sdSeg(u, vv, 0.12f, -0.86f, 0.55f, -0.42f, 0.12f);
      return minf(head, minf(stem, flag));
    }
    case 7: {
      float r = sqrtf(u * u + v * v), sec = kPi / 4;
      float a = atan2f(v, u) + t * 0.9f * side;
      a -= sec * roundf(a / sec);
      return minf(r - 0.46f, sdSeg(r * cosf(a), r * sinf(a), 0.66f, 0, 0.98f, 0, 0.1f));
    }
    case 8: {
      float a = sinf(t * 1.6f) * 0.16f, c = cosf(a), s = sinf(a);
      float x = c * u + s * v, y = -s * u + c * v;
      return maxf(sdCircle(x, y, 0.86f), -sdCircle(x - 0.42f, y + 0.24f, 0.7f));
    }
    case 9: {
      float f = hash(static_cast<int32_t>(floorf(t * 14))) < 0.12f ? 0.86f : 1;
      return sdPoly(u / f, v / f, kBolt, 6) * f;
    }
    case 10: {
      float r = sqrtf(u * u + v * v), a = atan2f(v, u) + t * 1.8f * side;
      float R = 0.74f + 0.2f * clampf(cosf(8 * a) * 2.4f, -1, 1);
      return maxf((r - R) * 0.8f, 0.3f - r);
    }
    case 11: {
      float k = 1 + 0.07f * sinf(t * 7);
      float x = u / k, y = v / k, r = sqrtf(x * x + y * y);
      float d = minf(fabsf(r - 0.7f) - 0.1f, r - 0.18f);
      d = minf(d, minf(sdSeg(x, y, 0, -1.04f, 0, -0.42f, 0.08f), sdSeg(x, y, 0, 0.42f, 0, 1.04f, 0.08f)));
      d = minf(d, minf(sdSeg(x, y, -1.04f, 0, -0.42f, 0, 0.08f), sdSeg(x, y, 0.42f, 0, 1.04f, 0, 0.08f)));
      return d * k;
    }
    case 12: {
      float x = u + sinf(t * 1.4f) * 0.07f;
      float d = sdCircle(x + 0.42f, v - 0.1f, 0.42f);
      d = smin(d, sdCircle(x - 0.05f, v + 0.14f, 0.55f), 0.12f);
      d = smin(d, sdCircle(x - 0.5f, v - 0.12f, 0.38f), 0.12f);
      return smin(d, sdBox(x, v - 0.3f, 0.86f, 0.24f, 0.24f), 0.1f);
    }
    case 13: {
      float k = 1 + sinf(t * 5) * 0.05f;
      float x = u * k, y = v / k;
      return smin(sdCircle(x, y - 0.32f, 0.56f), sdPoly(x, y, kDrop, 3), 0.1f);
    }
    default:
      return sdCircle(u, v, 0.8f);
  }
}

int iconIndex(const char* name, size_t len) {
  for (int i = 0; i < kIconCount; ++i) {
    if (strlen(kIcons[i]) == len && strncasecmp(kIcons[i], name, len) == 0) return i;
  }
  return 0;
}

// ── dot-matrix text ──────────────────────────────────────────────────────────────────────────────────────────────

struct Sprite {
  int w = 0, h = 7, n = 0;
  uint8_t bits[40 * 6 * 7];
  bool at(int i, int j) const { return bits[j * w + i] != 0; }
};
Sprite sprA, sprB;   // the trick's text; the number before (count) or the colon-less time (clock)

void textSprite(const char* text, Sprite& sp) {
  uint8_t codes[40];
  int n = 0;
  const unsigned char* p = reinterpret_cast<const unsigned char*>(text ? text : "");
  while (*p && n < 40) {
    int g;
    if (*p < 0x80) {
      int c = toupper(*p++);
      g = (c >= 32 && c < 96) ? c - 32 : 31;
    } else {
      // UTF-8: a heart (U+2665, U+2764) is '@'; anything else shows as '?'
      int len = *p >= 0xF0 ? 4 : *p >= 0xE0 ? 3 : 2;
      bool heart = len == 3 && ((p[0] == 0xE2 && p[1] == 0x99 && p[2] == 0xA5) || (p[0] == 0xE2 && p[1] == 0x9D && p[2] == 0xA4));
      g = heart ? '@' - 32 : 31;
      for (int i = 0; i < len && *p; ++i) ++p;
      if (*p == 0xEF && p[1] == 0xB8 && p[2] == 0x8F) p += 3;   // the emoji variation selector after ❤
    }
    codes[n++] = static_cast<uint8_t>(g);
  }
  if (!n) codes[n++] = 0;
  sp.n = n;
  sp.w = n * 6 - 1;
  sp.h = 7;
  memset(sp.bits, 0, sp.w * sp.h);
  for (int k = 0; k < n; ++k)
    for (int j = 0; j < 7; ++j)
      for (int i = 0; i < 5; ++i)
        if (kFont[codes[k]][j] & (0x10 >> i)) sp.bits[j * sp.w + k * 6 + i] = 1;
}

float sdSprite(float x, float y, const Sprite& sp, float s, float wave, float t) {
  float hw = sp.w * s * 0.5f, hh = sp.h * s * 0.5f;
  float ox = fabsf(x) - hw, oy = fabsf(y) - hh - wave;
  if (ox > s || oy > s) {
    float a = maxf(ox, 0), b = maxf(oy, 0);
    return sqrtf(a * a + b * b);
  }
  float half = s * 0.5f, rr = s * 0.36f;
  int fu = static_cast<int>(floorf((x + hw) / s));
  float d = 1e9f;
  for (int i = fu - 1; i <= fu + 1; i++) {
    if (i < 0 || i >= sp.w) continue;
    float shift = wave != 0 ? roundf(wave * sinf(t * 5 + (i / 6) * 0.9f)) : 0;
    int fv = static_cast<int>(floorf((y - shift + hh) / s));
    for (int j = fv - 1; j <= fv + 1; j++) {
      if (j < 0 || j >= sp.h || !sp.at(i, j)) continue;
      d = minf(d, sdBox(x - ((i + 0.5f) * s - hw), y - shift - ((j + 0.5f) * s - hh), half, half, rr));
    }
  }
  return d < 1e9f ? d : s * 0.9f;
}

// ── scenes ───────────────────────────────────────────────────────────────────────────────────────────────────────

enum : uint8_t { P_EYE = 1, P_CIRCLE, P_BOX, P_RING, P_SEG, P_ICON, P_SPRITE, P_BARS };

struct Prim {
  uint8_t k = 0;
  float x = 0, y = 0, rot = 0, c = 1, s = 0, sx = 1, sy = 1, ox = 0, oy = 0, grow = 0, pad = 1;
  float b[4] = {0, 0, 0, 0};
  EyeGeom e;                        // eye
  float r = 0, hw = 0, hh = 0, t = 0;  // circle r; box hw hh r; ring + t
  float ax = 0, ay = 0, bx = 0, by = 0;  // segment
  int id = 0; float R = 0, it = 0, side = 1;  // icon
  const Sprite* sp = nullptr; float ss = 1, wave = 0;  // sprite (it = time)
  int n = 0; float gap = 0, hs[3] = {0, 0, 0};  // bars
  float mx = -1e9f, my = -1e9f, md = 0;
};

struct Item {
  int p = -1, q = -1;
  float mix = 0, sweep = 0;
};

struct Group {
  bool cut = false;
  float k = 0;
  int first = 0, count = 0;
};

struct Scene {
  static constexpr int kPrims = 40, kItems = 32, kGroups = 16;
  Prim prims[kPrims];
  int np = 0;
  Item items[kItems];
  int ni = 0;
  Group groups[kGroups];
  int ng = 0;
  bool open = false;
  float glitch = 0;
  int step = 0;

  void clear() { np = ni = ng = 0; open = false; glitch = 0; step = 0; }

  // A primitive: fill it in, then finish() it.
  Prim* prim(uint8_t k) {
    if (np >= kPrims) return nullptr;
    Prim* p = &prims[np++];
    *p = Prim();
    p->k = k;
    return p;
  }
  int finish(Prim* p) {
    if (!p) return -1;
    p->c = cosf(p->rot);
    p->s = sinf(p->rot);
    float ex = 1, ey = 1;
    switch (p->k) {
      case P_EYE: ex = p->e.w * 0.5f + 1; ey = p->e.h * 0.5f + 1; break;
      case P_CIRCLE: ex = ey = p->r; break;
      case P_BOX: case P_RING: ex = p->hw + p->t; ey = p->hh + p->t; break;
      case P_SEG: ex = maxf(fabsf(p->ax), fabsf(p->bx)) + p->r; ey = maxf(fabsf(p->ay), fabsf(p->by)) + p->r; break;
      case P_ICON: ex = ey = p->R * 1.25f; break;
      case P_SPRITE: ex = p->sp->w * p->ss * 0.5f + 1; ey = p->sp->h * p->ss * 0.5f + 1 + p->wave; break;
      case P_BARS: ex = p->n * p->gap * 0.5f + p->hw; ey = maxf(p->hs[0], maxf(p->hs[1], p->hs[2])) + 1; break;
      default: break;
    }
    float m = maxf(p->sx, p->sy);
    if (p->rot != 0) {
      float cx = p->ox * p->sx, cy = p->oy * p->sy;
      float rad = sqrtf(cx * cx + cy * cy) + sqrtf(ex * ex + ey * ey) * m + p->grow + 1;
      p->b[0] = p->x - rad; p->b[1] = p->y - rad; p->b[2] = p->x + rad; p->b[3] = p->y + rad;
    } else {
      p->b[0] = p->x + (p->ox - ex) * p->sx - p->grow - 1;
      p->b[1] = p->y + (p->oy - ey) * p->sy - p->grow - 1;
      p->b[2] = p->x + (p->ox + ex) * p->sx + p->grow + 1;
      p->b[3] = p->y + (p->oy + ey) * p->sy + p->grow + 1;
    }
    return static_cast<int>(p - prims);
  }

  void begin(bool cut, float k = 0) {
    if (ng >= kGroups) return;
    Group& g = groups[ng];
    g.cut = cut;
    g.k = k;
    g.first = ni;
    g.count = 0;
    open = true;
  }
  void add(int p, int q = -1, float mix = 0, float sweep = 0) {
    if (!open || p < 0 || ni >= kItems) return;
    Item& it = items[ni++];
    it.p = p;
    it.q = q;
    it.mix = q >= 0 ? sat(mix) : 0;
    it.sweep = sweep;
    groups[ng].count++;
  }
  void end() {
    if (!open) return;
    open = false;
    Group& g = groups[ng];
    if (!g.count) return;
    if (g.k > 0) {
      for (int i = g.first; i < g.first + g.count; ++i) {
        for (int idx : {items[i].p, items[i].q}) {
          if (idx < 0) continue;
          Prim& p = prims[idx];
          p.b[0] -= g.k; p.b[1] -= g.k; p.b[2] += g.k; p.b[3] += g.k; p.pad += g.k;
        }
      }
    }
    ng++;
  }
};

float evalPrimNow(const Prim& p, float x, float y) {
  if (x < p.b[0] || x > p.b[2] || y < p.b[1] || y > p.b[3]) {
    float dx = maxf(maxf(p.b[0] - x, 0), x - p.b[2]), dy = maxf(maxf(p.b[1] - y, 0), y - p.b[3]);
    return sqrtf(dx * dx + dy * dy) + p.pad;
  }
  float dx = x - p.x, dy = y - p.y;
  if (p.rot != 0) {
    float rx = p.c * dx + p.s * dy;
    dy = -p.s * dx + p.c * dy;
    dx = rx;
  }
  float lx = dx / p.sx - p.ox, ly = dy / p.sy - p.oy;
  float d;
  switch (p.k) {
    case P_EYE: d = sdEye(lx, ly, p.e); break;
    case P_CIRCLE: d = sdCircle(lx, ly, p.r); break;
    case P_BOX: d = sdBox(lx, ly, p.hw, p.hh, p.r); break;
    case P_RING: d = fabsf(sdBox(lx, ly, p.hw, p.hh, p.r)) - p.t; break;
    case P_SEG: d = sdSeg(lx, ly, p.ax, p.ay, p.bx, p.by, p.r); break;
    case P_ICON: d = sdIcon(p.id, lx / p.R, ly / p.R, p.it, p.side) * p.R; break;
    case P_SPRITE: d = sdSprite(lx, ly, *p.sp, p.ss, p.wave, p.it); break;
    case P_BARS:
      d = 1e9f;
      for (int i = 0; i < p.n; i++) d = minf(d, sdBox(lx - (i - (p.n - 1) * 0.5f) * p.gap, ly, p.hw, p.hs[i], p.hw));
      break;
    default: d = 1e9f;
  }
  return d * minf(p.sx, p.sy) - p.grow;
}

float evalPrim(Prim& p, float x, float y) {
  if (x == p.mx && y == p.my) return p.md;
  p.mx = x;
  p.my = y;
  return p.md = evalPrimNow(p, x, y);
}

float evalItem(Scene& sc, const Item& it, float x, float y) {
  Prim& p = sc.prims[it.p];
  if (it.q < 0 || (it.mix <= 0 && it.sweep == 0)) return evalPrim(p, x, y);
  float m = it.mix;
  if (it.sweep != 0) m = sat(m * (1 + it.sweep) - it.sweep * (x / W));
  if (m <= 0) return evalPrim(p, x, y);
  Prim& q = sc.prims[it.q];
  if (m >= 1) return evalPrim(q, x, y);
  return lerpf(evalPrim(p, x, y), evalPrim(q, x, y), m);
}

int glitchShift(const Scene& sc, int y) {
  if (sc.glitch == 0) return 0;
  int band = static_cast<int>(floorf(y / 3.0f));
  if (hash(band * 13 + sc.step * 101) > 0.42f * sc.glitch) return 0;
  return static_cast<int>(roundf((hash(band * 31 + sc.step * 7) - 0.5f) * 22 * sc.glitch));
}

inline void setPx(uint8_t* f, int x, int y, bool on) {
  uint8_t& b = f[y * (W / 8) + (x >> 3)];
  if (on) b |= 1 << (x & 7);
  else b &= ~(1 << (x & 7));
}

void rasterize(Scene& sc, uint8_t* frame) {
  memset(frame, 0, W * H / 8);
  for (int gi = 0; gi < sc.ng; ++gi) {
    const Group& g = sc.groups[gi];
    float x0 = 1e9f, y0 = 1e9f, x1 = -1e9f, y1 = -1e9f;
    for (int i = g.first; i < g.first + g.count; ++i) {
      const Item& it = sc.items[i];
      for (int idx : {it.p, it.q}) {
        if (idx < 0 || (idx == it.q && it.mix <= 0 && it.sweep == 0)) continue;
        const float* b = sc.prims[idx].b;
        x0 = minf(x0, b[0]); y0 = minf(y0, b[1]); x1 = maxf(x1, b[2]); y1 = maxf(y1, b[3]);
      }
    }
    float pad = g.k + 1 + (sc.glitch != 0 ? 12 : 0);
    int rx0 = static_cast<int>(clampf(floorf(x0 - pad), 0, W)), rx1 = static_cast<int>(clampf(ceilf(x1 + pad), 0, W));
    int ry0 = static_cast<int>(clampf(floorf(y0 - pad), 0, H)), ry1 = static_cast<int>(clampf(ceilf(y1 + pad), 0, H));
    for (int ry = ry0; ry < ry1; ++ry) {
      float y = ry + 0.5f;
      int shift = glitchShift(sc, ry);
      for (int rx = rx0; rx < rx1; ++rx) {
        float x = rx + 0.5f - shift;
        float d = evalItem(sc, sc.items[g.first], x, y);
        for (int i = g.first + 1; i < g.first + g.count; ++i) d = smin(d, evalItem(sc, sc.items[i], x, y), g.k);
        if (d <= 0) setPx(frame, rx, ry, !g.cut);
      }
    }
  }
  if (sc.glitch != 0) {
    float density = 0.02f * sc.glitch * sc.glitch;
    for (int y = 0; y < H; y++)
      for (int x = 0; x < W; x++)
        if (hash(x * 131 + y * 977 + sc.step * 7919) < density) setPx(frame, x, y, true);
  }
}

// ── the tricks ───────────────────────────────────────────────────────────────────────────────────────────────────

// An eye, moved (face.js eyeT).
struct M {
  const Eye* E = nullptr;
  float x = 0, y = 0, rot = 0, sx = 1, sy = 1;
  EyeGeom e;
  bool look = false;
  float lookX = 0, lookY = 0;
  float ps = 1;
  int icon = -1;
  float iconT = 0, side = 1;
};

M eyeT(const Eye& E) {
  M m;
  m.E = &E;
  m.x = E.cx;
  m.y = E.cy;
  m.e = E.e;
  m.side = E.e.inner;
  return m;
}
M& at(M& m, float x, float y) { m.x = x; m.y = y; return m; }
M& scaled(M& m, float sx, float sy) { m.sx = sx; m.sy = sy; return m; }
M& looking(M& m, float x, float y) { m.look = true; m.lookX = x; m.lookY = y; return m; }

int eyePrim(Scene& sc, const M& m, float grow = 0) {
  Prim* p = sc.prim(P_EYE);
  if (!p) return -1;
  p->x = m.x; p->y = m.y; p->rot = m.rot; p->sx = m.sx; p->sy = m.sy; p->e = m.e; p->grow = grow;
  return sc.finish(p);
}

// The pupil (and its highlight) of a moved eye. False if it has none.
bool pupilOf(Scene& sc, const M& m, int& pupil, int& hl) {
  pupil = hl = -1;
  const Pupil& P = m.E->pupil;
  if (!P.has || m.ps <= 0.05f) return false;
  float ox = P.ox, oy = P.oy;
  if (m.look) {
    ox = P.vx + clampf(m.lookX, -1, 1) * P.roomX;
    oy = P.vy + clampf(m.lookY, -1, 1) * P.roomY;
  }
  auto base = [&](Prim* p) { p->x = m.x; p->y = m.y; p->rot = m.rot; p->sx = m.sx; p->sy = m.sy; p->ox = ox; p->oy = oy; };
  if (m.icon >= 0) {
    Prim* p = sc.prim(P_ICON);
    if (!p) return false;
    base(p);
    p->id = m.icon; p->R = (P.r + 1.6f) * m.ps; p->it = m.iconT; p->side = m.side;
    pupil = sc.finish(p);
    return true;
  }
  Prim* p = sc.prim(P_CIRCLE);
  if (!p) return false;
  base(p);
  p->r = P.r * m.ps;
  pupil = sc.finish(p);
  if (P.hl && m.ps > 0.9f && !m.look) {
    Prim* h = sc.prim(P_BOX);
    if (h) {
      base(h);
      h->ox = P.hx; h->oy = P.hy; h->hw = 1; h->hh = 1; h->r = 0;
      hl = sc.finish(h);
    }
  }
  return true;
}

void layer(Scene& sc, const M* ms, int n, float k) {
  sc.begin(false, k);
  for (int i = 0; i < n; ++i) sc.add(eyePrim(sc, ms[i]));
  sc.end();
  int pupils[2] = {-1, -1}, hls[2] = {-1, -1};
  for (int i = 0; i < n && i < 2; ++i) pupilOf(sc, ms[i], pupils[i], hls[i]);
  bool outline = n > 0 && ms[0].E->e.outline;
  sc.begin(!outline);
  for (int i = 0; i < n && i < 2; ++i) sc.add(pupils[i]);
  sc.end();
  if (!outline) {
    sc.begin(false);
    for (int i = 0; i < n && i < 2; ++i) sc.add(hls[i]);
    sc.end();
  }
}

// Eyes with their pupils; front: the index of the eye in front (-1: none), with a dark halo around it.
void paintEyes(Scene& sc, const M* ms, int n, float k = 0, int front = -1) {
  if (front < 0 || n < 2) {
    layer(sc, ms, n, k);
    return;
  }
  layer(sc, &ms[1 - front], 1, k);
  sc.begin(true);
  sc.add(eyePrim(sc, ms[front], 2.2f));
  sc.end();
  layer(sc, &ms[front], 1, k);
}

int textPrim(Scene& sc, const Sprite& sp, float cx, float cy, float s, float sx = 1, float sy = 1, float wave = 0, float t = 0) {
  Prim* p = sc.prim(P_SPRITE);
  if (!p) return -1;
  p->x = floorf(cx - sp.w * s / 2) + sp.w * s / 2;
  p->y = floorf(cy - sp.h * s / 2) + sp.h * s / 2;
  p->sp = &sp; p->ss = s; p->sx = sx; p->sy = sy; p->wave = wave; p->it = t;
  return sc.finish(p);
}
float textScale(int n) { return minf(7, floorf(124.0f / (6 * n - 1))); }

int circlePrim(Scene& sc, float x, float y, float r) {
  Prim* p = sc.prim(P_CIRCLE);
  if (!p) return -1;
  p->x = x; p->y = y; p->r = r;
  return sc.finish(p);
}

enum TrickId {
  T_ICON, T_PUPILS, T_SPELL, T_COUNT, T_CLOCK, T_ORBIT, T_SWAP, T_PEEK, T_BOUNCE, T_MERGE, T_ROLL, T_STACK, T_MELT,
  T_SCAN, T_LOADING, T_LISTEN, T_GLITCH, T_COUNT_OF
};
struct TrickDef {
  const char* name;
  float intro, outro, hold;
  const char* about;
};
const TrickDef kTricks[T_COUNT_OF] = {
    {"icon", 0.45f, 0.4f, 2.4f, "both eyes melt into objects (icon heart | icon sun moon)"},
    {"pupils", 0.3f, 0.3f, 2.6f, "the pupils turn into objects (pupils heart)"},
    {"spell", 0.6f, 0.5f, -1, "the eyes melt into words; long text marquees through"},
    {"count", 0.4f, 0.45f, -1, "countdown: the eyes become numbers that melt into the next"},
    {"clock", 0.6f, 0.5f, 3, "the eyes become the time, colon blinking"},
    {"orbit", 0, 0, 2.6f, "the eyes swing around each other like twin stars"},
    {"swap", 0, 0, 2.2f, "leapfrog: one eye hops over the other, then back"},
    {"peek", 0, 0, 3.8f, "the eyes dash off the edge, one peeks back in from the other side"},
    {"bounce", 0, 0, 3.8f, "the pair ricochets around the screen"},
    {"merge", 0, 0, 3.6f, "the eyes ooze into one cyclops eye, then split apart"},
    {"roll", 0, 0, 3.0f, "a barrel roll, then dizzy spiral pupils"},
    {"stack", 0, 0, 3.0f, "a wobbly totem: one eye on top of the other"},
    {"melt", 0, 0, 3.9f, "the eyes drip into puddles and pull themselves back up"},
    {"scan", 0.45f, 0.45f, 2.4f, "a visor with a light sweeping back and forth"},
    {"loading", 0.5f, 0.5f, 2.2f, "a spinner made of the two eyes"},
    {"listen", 0.45f, 0.45f, 3, "the eyes become equalizer bars"},
    {"glitch", 0, 0, 1.3f, "the eyes tear into sliding bands and static"},
};

float amount(const TrickDef& d, float T, float D) {
  if (d.intro == 0 && d.outro == 0) return 1;
  float a = d.intro > 0 ? easeInOut(T / d.intro) : 1;
  float b = (d.outro > 0 && D >= 0) ? easeInOut((T - (D - d.outro)) / d.outro) : 0;
  return sat(a * (1 - b));
}

// Eyes melting into prim q (each eye: item eye -> q, mix m), with their pupils shrinking away.
void eyesInto(Scene& sc, M* ms, int q, float m, float sweep, bool pupils) {
  sc.begin(false);
  for (int i = 0; i < 2; ++i) sc.add(eyePrim(sc, ms[i]), q, m, sweep);
  sc.end();
  if (pupils) {
    int p[2], h[2];
    for (int i = 0; i < 2; ++i) pupilOf(sc, ms[i], p[i], h[i]);
    sc.begin(true);
    for (int i = 0; i < 2; ++i) sc.add(p[i]);
    sc.end();
  }
}

}  // namespace

// ── EyeTricks ────────────────────────────────────────────────────────────────────────────────────────────────────

int EyeTricks::count() { return T_COUNT_OF; }
const char* EyeTricks::name(int i) { return (i >= 0 && i < T_COUNT_OF) ? kTricks[i].name : ""; }
const char* EyeTricks::about(int i) { return (i >= 0 && i < T_COUNT_OF) ? kTricks[i].about : ""; }
int EyeTricks::iconCount() { return kIconCount; }
const char* EyeTricks::iconName(int i) { return (i >= 0 && i < kIconCount) ? kIcons[i] : ""; }
const char* EyeTricks::playing() const { return trick_ >= 0 ? kTricks[trick_].name : ""; }

bool EyeTricks::start(const char* name, const char* arg, int32_t ms, uint32_t nowMs) {
  int id = -1;
  for (int i = 0; i < T_COUNT_OF; ++i) {
    if (strcasecmp(name ? name : "", kTricks[i].name) == 0) id = i;
  }
  if (id < 0) return false;
  const TrickDef& d = kTricks[id];
  const char* a = arg ? arg : "";
  while (*a == ' ') ++a;
  float hold = d.hold;
  bool fixed = false;
  switch (id) {
    case T_ICON: {
      const char* sp = a;
      while (*sp && *sp != ' ' && *sp != ',') ++sp;
      iconA_ = static_cast<uint8_t>(*a ? iconIndex(a, sp - a) : 0);
      while (*sp == ' ' || *sp == ',') ++sp;
      const char* e = sp;
      while (*e && *e != ' ' && *e != ',') ++e;
      iconB_ = *sp ? static_cast<uint8_t>(iconIndex(sp, e - sp)) : iconA_;
      break;
    }
    case T_PUPILS: {
      size_t len = strlen(a);
      while (len && a[len - 1] == ' ') --len;
      iconA_ = static_cast<uint8_t>(len ? iconIndex(a, len) : 0);
      break;
    }
    case T_SPELL: {
      textSprite(*a ? a : "HI", sprA);
      float s = textScale(sprA.n);
      scroll_ = s < 2;
      if (!scroll_) {
        cell_ = s;
        hold = maxf(1.3f, sprA.n * 0.32f);
      } else {
        cell_ = 3;
        fixed = true;
        hold = (W + 8 + sprA.w * 3) / 46.0f - 0.4f;
      }
      break;
    }
    case T_COUNT:
      count_ = static_cast<int>(clampf(atoi(a) > 0 ? atoi(a) : 3, 1, 99));
      fixed = true;
      hold = count_ * 0.9f - 0.4f;
      break;
    case T_CLOCK: {
      strncpy(text_, a, sizeof(text_) - 1);
      text_[sizeof(text_) - 1] = 0;
      if (!text_[0]) {
        time_t now = time(nullptr);
        struct tm t;
        localtime_r(&now, &t);
        if (t.tm_year + 1900 < 2020) strcpy(text_, "?:??");   // the clock isn't set yet
        else snprintf(text_, sizeof(text_), "%d:%02d", t.tm_hour % 12 ? t.tm_hour % 12 : 12, t.tm_min);
      }
      textSprite(text_, sprA);
      char off[48];
      strcpy(off, text_);
      for (char* c = off; *c; ++c) if (*c == ':') { *c = ' '; break; }
      textSprite(off, sprB);
      break;
    }
    default:
      break;
  }
  if ((d.intro > 0 || d.outro > 0) && !fixed && ms != 0) {
    hold = ms < 0 ? -1 : maxf(0.2f, ms / 1000.0f - d.intro - d.outro);
    dur_ = ms < 0 ? -1 : d.intro + hold + d.outro;
  } else {
    if (hold < 0) hold = 1.5f;
    dur_ = d.intro + hold + d.outro;
  }
  trick_ = id;
  startMs_ = nowMs;
  return true;
}

void EyeTricks::stop(uint32_t nowMs, bool now) {
  if (trick_ < 0) return;
  const TrickDef& d = kTricks[trick_];
  if (now || (d.intro == 0 && d.outro == 0)) {
    trick_ = -1;
    return;
  }
  float T = (nowMs - startMs_) / 1000.0f;
  if (dur_ < 0 || T < dur_ - d.outro) dur_ = maxf(T, d.intro) + d.outro;
}

bool EyeTricks::active(uint32_t nowMs) {
  if (trick_ < 0) return false;
  if (dur_ >= 0 && (nowMs - startMs_) / 1000.0f >= dur_) trick_ = -1;
  return trick_ >= 0;
}

const uint8_t* EyeTricks::render(const Home& home, uint32_t nowMs, float level) {
  static Scene sc;
  sc.clear();
  if (trick_ < 0) {
    memset(frame_, 0, sizeof(frame_));
    return frame_;
  }
  const TrickDef& d = kTricks[trick_];
  float T = (nowMs - startMs_) / 1000.0f;
  float D = dur_;                // < 0: held
  float Dx = D < 0 ? 1e9f : D;   // for "time until the end"
  const Eye& L = home.L;
  const Eye& R = home.R;
  float cy = (L.cy + R.cy) / 2, cx = (L.cx + R.cx) / 2;
  M ms[2] = {eyeT(L), eyeT(R)};
  float m = amount(d, T, D);

  switch (trick_) {
    case T_ICON: {
      float pop = T < d.intro ? easeOutBack(T / d.intro) : 1;
      ms[0].ps = ms[1].ps = 1 - m * 2;
      if (m <= 0) { paintEyes(sc, ms, 2); break; }
      sc.begin(false);
      for (int i = 0; i < 2; ++i) {
        Prim* p = sc.prim(P_ICON);
        if (!p) break;
        p->x = ms[i].x; p->y = ms[i].y; p->id = i ? iconB_ : iconA_; p->R = 15.5f * (0.6f + 0.4f * pop);
        p->it = T; p->side = i ? -1 : 1;
        int q = sc.finish(p);
        sc.add(eyePrim(sc, ms[i]), q, m);
      }
      sc.end();
      if (m < 0.5f) {
        int p[2], h[2];
        for (int i = 0; i < 2; ++i) pupilOf(sc, ms[i], p[i], h[i]);
        sc.begin(true);
        for (int i = 0; i < 2; ++i) sc.add(p[i]);
        sc.end();
      }
      break;
    }
    case T_PUPILS: {
      float g = T < d.intro ? easeOutBack(T / d.intro) : 1 - easeIn((T - (Dx - d.outro)) / d.outro);
      if (m > 0) {
        for (M& mm : ms) { mm.icon = iconA_; mm.iconT = T; mm.ps = maxf(0.05f, g); }
      }
      paintEyes(sc, ms, 2);
      break;
    }
    case T_SPELL: {
      if (scroll_) {
        float out = easeIn(T / 0.5f), back = easeOutBack((T - (Dx - 0.6f)) / 0.6f);
        float dx = T < Dx - 0.6f ? -out * 120 : (1 - back) * 120;
        if (T < 0.5f || T > Dx - 0.6f) {
          for (int i = 0; i < 2; ++i) {
            ms[i].x += dx;
            ms[i].sx = 1 + 0.25f * bump(T / 0.5f);
            looking(ms[i], T < 1 ? -1 : 1, 0);
          }
          paintEyes(sc, ms, 2);
        }
        float x = W + 4 + sprA.w * cell_ / 2 - 46 * (T - 0.3f);
        sc.begin(false);
        sc.add(textPrim(sc, sprA, x, 32, cell_));
        sc.end();
        break;
      }
      ms[0].ps = ms[1].ps = 1 - m * 3;
      if (m <= 0) { paintEyes(sc, ms, 2); break; }
      bool holding = T > d.intro && T < Dx - d.outro;
      int tp = textPrim(sc, sprA, 64, 32, cell_, 1, 1, holding && cell_ <= 4 ? 1.4f : 0, T);
      eyesInto(sc, ms, tp, m, T < d.intro ? 0.7f : 0, m < 0.35f);
      break;
    }
    case T_COUNT: {
      ms[0].ps = ms[1].ps = 1 - m * 3;
      if (m <= 0) { paintEyes(sc, ms, 2); break; }
      const float step = 0.9f;
      int k = static_cast<int>(clampf(floorf((T - d.intro + 0.4f) / step), 0, count_ - 1));
      float into = (T - d.intro + 0.4f) - k * step;
      char buf[4];
      snprintf(buf, sizeof(buf), "%d", count_ - k);
      textSprite(buf, sprA);
      snprintf(buf, sizeof(buf), "%d", count_ - (k > 0 ? k - 1 : 0));
      textSprite(buf, sprB);
      float pop = k > 0 ? 1 + 0.18f * bump(into / 0.35f) : 1;
      int tq = textPrim(sc, sprA, 64, 32, textScale(sprA.n), pop, pop);
      if (k > 0 && into < 0.25f) {
        int tp = textPrim(sc, sprB, 64, 32, textScale(sprB.n));
        sc.begin(false);
        sc.add(tp, tq, easeInOut(into / 0.25f));
        sc.end();
      } else {
        eyesInto(sc, ms, tq, m, 0, false);
      }
      break;
    }
    case T_CLOCK: {
      ms[0].ps = ms[1].ps = 1 - m * 3;
      if (m <= 0) { paintEyes(sc, ms, 2); break; }
      const Sprite& sp = (T > d.intro && T < Dx - d.outro && static_cast<int>(floorf(T * 2)) % 2) ? sprB : sprA;
      int tp = textPrim(sc, sp, 64, 32, textScale(sp.n));
      eyesInto(sc, ms, tp, m, T < d.intro ? 0.7f : 0, false);
      break;
    }
    case T_ORBIT: {
      float a = easeInOut(T / Dx) * kPi * 2, half = (R.cx - L.cx) / 2;
      float z[2] = {sinf(a + kPi), sinf(a)};
      for (int i = 0; i < 2; ++i) {
        float th = a + (i ? 0 : kPi), s = 1 - 0.26f * z[i];
        at(ms[i], cx + cosf(th) * half, cy - z[i] * 6);
        scaled(ms[i], s, s);
        looking(ms[i], -cosf(th) * 0.8f, 0);
      }
      paintEyes(sc, ms, 2, 0, z[0] < z[1] ? 0 : 1);
      break;
    }
    case T_SWAP: {
      auto hop = [&](float t0) { return easeInOut((T - t0) / 0.85f); };
      float p1 = hop(0.05f), p2 = hop(1.15f);
      float sq = maxf(bump((T - 0.9f) / 0.22f), bump((T - 2.0f) / 0.22f));
      float ax, ay, bx, by, as = 1, bs = 1;
      int front;
      if (T < 1.1f) {
        ax = lerpf(L.cx, R.cx, p1); ay = L.cy - sinf(kPi * p1) * 17;
        bx = lerpf(R.cx, L.cx, p1); by = R.cy + sinf(kPi * p1) * 5;
        bs = 1 - 0.25f * sinf(kPi * p1); front = 0;
      } else {
        bx = lerpf(L.cx, R.cx, p2); by = R.cy - sinf(kPi * p2) * 17;
        ax = lerpf(R.cx, L.cx, p2); ay = L.cy + sinf(kPi * p2) * 5;
        as = 1 - 0.25f * sinf(kPi * p2); front = 1;
      }
      at(ms[0], ax, ay + sq * 3);
      scaled(ms[0], as * (1 + 0.14f * sq), as * (1 - 0.2f * sq));
      looking(ms[0], T < 1.1f ? 1 : -1, -0.3f);
      at(ms[1], bx, by + sq * 3);
      scaled(ms[1], bs * (1 + 0.14f * sq), bs * (1 - 0.2f * sq));
      looking(ms[1], T < 1.1f ? -1 : 1, -0.3f);
      paintEyes(sc, ms, 2, 0, front);
      break;
    }
    case T_PEEK: {
      if (T < 0.55f) {
        float p = easeIn(T / 0.55f);
        for (M& mm : ms) {
          mm.x += p * 115;
          scaled(mm, 1 + 0.3f * bump(T / 0.55f), 1 - 0.15f * bump(T / 0.55f));
          looking(mm, 1, 0);
        }
        paintEyes(sc, ms, 2);
      } else if (T < 1.05f) {
        // nobody home
      } else if (T < 2.75f) {
        float t = T - 1.05f;
        float inn = easeOutBack(t / 0.4f) - easeIn((t - 1.45f) / 0.25f);
        float blink = bump((t - 1.1f) / 0.18f);
        M one = eyeT(R);
        at(one, -18 + inn * 27, R.cy + 4);
        one.rot = 0.28f;
        one.sy = 1 - 0.9f * blink;
        if (t < 0.6f) looking(one, 1, 0);
        else if (t < 1.0f) looking(one, 0.4f, -1);
        else looking(one, 1, 0.2f);
        paintEyes(sc, &one, 1);
      } else {
        float p = easeOutBack((T - 2.75f) / 0.9f);
        for (M& mm : ms) {
          mm.x -= (1 - p) * 120;
          mm.sx = 1 + 0.25f * bump((T - 2.75f) / 0.6f);
          if (T < 3.5f) looking(mm, 1, 0);
        }
        paintEyes(sc, ms, 2);
      }
      break;
    }
    case T_BOUNCE: {
      float env = smooth(T / 0.45f) * (1 - smooth((T - (Dx - 0.65f)) / 0.65f));
      float s = lerpf(1, 0.55f, env);
      float tx = tri(T * 0.62f), ty = tri(T * 0.95f + 0.13f);
      float ox = 38 * env * tx, oy = 20 * env * ty;
      float sqx = env * sat((fabsf(tx) - 0.86f) / 0.14f), sqy = env * sat((fabsf(ty) - 0.8f) / 0.2f);
      float vx = tri(T * 0.62f + 0.01f) - tx, vy = tri(T * 0.95f + 0.14f) - ty;
      for (M& mm : ms) {
        at(mm, cx + (mm.E->cx - cx) * s * (1 - 0.25f * sqx) + ox, mm.E->cy + oy);
        scaled(mm, s * (1 - 0.3f * sqx + 0.15f * sqy), s * (1 - 0.3f * sqy + 0.15f * sqx));
        if (env > 0.3f) looking(mm, sgn(vx), sgn(vy) * 0.6f);
      }
      paintEyes(sc, ms, 2);
      break;
    }
    case T_MERGE: {
      float p, s, k;
      if (T < 1.0f) { p = easeInOut(T / 1.0f); s = lerpf(1, 1.25f, p); k = 14; }
      else if (T < 2.4f) { p = 1; s = 1.25f + 0.03f * sinf((T - 1) * 6); k = 14; }
      else { float q = (T - 2.4f) / 1.2f; p = 1 - easeOutBack(q); s = lerpf(1.25f, 1, easeInOut(q)); k = 14 * (1 - easeIn(q)); }
      float t = T - 1.0f;
      float lx = t < 0.4f ? 0 : t < 0.8f ? -1 : t < 1.2f ? 1 : 0, ly = (t >= 0.4f && t < 1.2f) ? -0.2f : 0;
      float blink = bump((T - 2.1f) / 0.2f);
      for (int i = 0; i < 2; ++i) {
        M& mm = ms[i];
        mm.x = lerpf(mm.E->cx, cx, p) + (i ? 1 : -1) * 6 * bump((T - 2.4f) / 0.5f);
        scaled(mm, s * (1 + 0.25f * bump((T - 2.4f) / 0.5f)), s * (1 - 0.95f * blink));
        if (T > 1.0f && T < 2.5f) looking(mm, lx, ly);
      }
      paintEyes(sc, ms, 2, k);
      break;
    }
    case T_ROLL: {
      float rcx = 64, p = easeInOut(T / 1.3f), a = p * kPi * 2, s = 1 - 0.34f * bump(T / 1.3f);
      float ca = cosf(a), sa = sinf(a);
      bool dizzy = T > 1.3f;
      float wob = dizzy ? sinf(T * 13) * 2.5f * (1 - sat((T - 1.3f) / 1.7f)) : 0;
      for (M& mm : ms) {
        float dx = (mm.E->cx - rcx) * s, dy = (mm.E->cy - cy) * s;
        at(mm, rcx + ca * dx - sa * dy + wob, cy + sa * dx + ca * dy);
        mm.rot = a;
        scaled(mm, s, s);
        mm.icon = dizzy && T < Dx - 0.25f ? 2 : -1;
        mm.iconT = T;
        mm.ps = dizzy ? 1 - easeIn((T - (Dx - 0.25f)) / 0.25f) : 1;
      }
      paintEyes(sc, ms, 2);
      break;
    }
    case T_STACK: {
      const float s = 0.82f;
      float up = easeInOut(T / 0.6f), down = easeInOut((T - 2.2f) / 0.6f);
      float p = up * (1 - down);
      float arc = sinf(kPi * (T < 1 ? up : down)) * 12;
      float wob = (T > 0.6f && T < 2.2f) ? sinf((T - 0.6f) * 9) * 4 * expf(-(T - 0.6f) * 1.4f) : 0;
      float land = maxf(bump((T - 0.55f) / 0.2f), bump((T - 2.75f) / 0.2f));
      bool look = T > 0.8f && T < 1.5f;
      M& top = ms[0];
      at(top, lerpf(L.cx, 64 + wob, p), lerpf(L.cy, cy - 15.5f, p) - arc);
      scaled(top, lerpf(1, s, p) * (1 + 0.12f * land), lerpf(1, s, p) * (1 - 0.18f * land));
      top.rot = wob * 0.03f;
      if (look) looking(top, 0, 1);
      M& bot = ms[1];
      at(bot, lerpf(R.cx, 64 + wob * 0.3f, p), lerpf(R.cy, cy + 15.5f, p));
      scaled(bot, lerpf(1, s, p) * (1 + 0.15f * land), lerpf(1, s, p) * (1 - 0.22f * land));
      if (look) looking(bot, 0, -1);
      paintEyes(sc, ms, 2, 0, 0);
      break;
    }
    case T_MELT: {
      float mm = T < 1.4f ? easeIn(T / 1.4f) : T < 2.3f ? 1 : 1 - easeOutBack((T - 2.3f) / 1.0f);
      for (M& e : ms) {
        const EyeGeom& g = e.E->e;
        float bot0 = e.E->cy + g.h / 2;
        float bot = lerpf(bot0, 63.5f, sat(mm)), ht = maxf(5, lerpf(g.h, 8, mm));
        e.e.h = ht;
        e.e.w = lerpf(g.w, g.w * 1.5f, sat(mm));
        e.e.rt = minf(e.e.rt, ht / 2);
        e.e.rb = lerpf(g.rb, 3, sat(mm));
        e.e.lid = g.lid * (1 - sat(mm));
        e.e.cheek = g.cheek * (1 - sat(mm));
        e.e.wave = 2.4f * bump(sat(mm));
        e.e.wavePh = T * 5;
        e.y = bot - ht / 2;
        e.ps = 1 - sat(mm * 2.5f);
      }
      paintEyes(sc, ms, 2);
      sc.begin(false);
      for (int k = 0; k < 2; ++k) {
        const Eye& E = k ? R : L;
        for (int i = 0; i < 2; i++) {
          float t0 = 0.35f + i * 0.45f + (E.e.inner > 0 ? 0 : 0.2f);
          float t = T - t0;
          if (t < 0 || t > 0.6f) continue;
          float y = E.cy + E.e.h / 2 * (1 - mm) + 2 + 60 * t * t * 2.5f;
          if (y < 62) sc.add(circlePrim(sc, E.cx + (i ? 8 : -7), y, 1.8f));
        }
      }
      sc.end();
      break;
    }
    case T_SCAN: {
      ms[0].ps = ms[1].ps = 1 - m * 3;
      if (m <= 0) { paintEyes(sc, ms, 2); break; }
      Prim* v = sc.prim(P_RING);
      v->x = 64; v->y = cy; v->hw = 52; v->hh = 7; v->r = 7; v->t = 0.75f;
      int visor = sc.finish(v);
      sc.begin(false, 4);
      for (int i = 0; i < 2; ++i) sc.add(eyePrim(sc, ms[i]), visor, m);
      sc.end();
      if (m > 0.6f) {
        float g = (m - 0.6f) / 0.4f;
        auto sweepX = [&](float t) { return 64 + 41 * sinf((t - d.intro) * 2.8f); };
        float vx = sweepX(T) - sweepX(T - 0.05f);
        sc.begin(false);
        for (int i = 0; i < 3; ++i) {
          if (i > 0 && fabsf(vx) <= 0.6f) continue;
          Prim* b = sc.prim(P_BOX);
          if (!b) break;
          b->x = sweepX(T - i * 0.07f); b->y = cy; b->hw = (7 - i * 2.2f) * g; b->hh = (4 - i * 1.0f) * g; b->r = 4;
          sc.add(sc.finish(b));
        }
        sc.end();
      }
      break;
    }
    case T_LOADING: {
      float spin = T * 6.2f, s = lerpf(1, 0.3f, m);
      auto posX = [&](float a) { return 64 + cosf(a) * 17; };
      auto posY = [&](float a) { return cy + sinf(a) * 16; };
      for (int i = 0; i < 2; ++i) {
        float a = spin + (i ? 0 : kPi);
        at(ms[i], lerpf(ms[i].E->cx, posX(a), m), lerpf(ms[i].E->cy, posY(a), m));
        scaled(ms[i], s, s);
        ms[i].ps = 1 - m * 2.5f;
      }
      paintEyes(sc, ms, 2);
      if (m > 0.8f) {
        sc.begin(false);
        for (float off : {0.0f, kPi}) {
          for (int i = 1; i <= 3; i++) {
            float a = spin + off - i * 0.55f;
            sc.add(circlePrim(sc, posX(a), posY(a), (3.6f - i * 0.8f) * (m - 0.8f) / 0.2f));
          }
        }
        sc.end();
      }
      break;
    }
    case T_LISTEN: {
      ms[0].ps = ms[1].ps = 1 - m * 3;
      if (m <= 0) { paintEyes(sc, ms, 2); break; }
      sc.begin(false);
      for (int e = 0; e < 2; ++e) {
        Prim* b = sc.prim(P_BARS);
        if (!b) break;
        b->x = ms[e].x; b->y = ms[e].y; b->n = 3; b->gap = 11; b->hw = 3.5f;
        for (int i = 0; i < 3; ++i) {
          float n = noise(T * 7 + i * 3.1f + e * 9.7f, 17);
          float v = level >= 0 ? sat(level * (0.6f + 0.8f * n)) : n;
          b->hs[i] = 2.5f + 13.5f * v * m;
        }
        int q = sc.finish(b);
        sc.add(eyePrim(sc, ms[e]), q, m);
      }
      sc.end();
      break;
    }
    case T_GLITCH: {
      sc.step = static_cast<int>(floorf(T * 22));
      sc.glitch = powf(bump(T / Dx), 0.6f);
      bool j = hash(sc.step * 3) < 0.3f * sc.glitch;
      if (j) {
        for (int i = 0; i < 2; ++i) {
          ms[i].sy = 0.35f + hash(sc.step + i) * 0.5f;
          ms[i].x = ms[i].E->cx + (hash(sc.step * 5 + i) - 0.5f) * 10;
        }
      }
      paintEyes(sc, ms, 2);
      break;
    }
    default:
      break;
  }
  rasterize(sc, frame_);
  return frame_;
}

}  // namespace tricks
