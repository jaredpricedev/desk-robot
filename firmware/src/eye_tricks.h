#pragma once

#include <stdint.h>

// Eye tricks: things Rocky's eyes do that real eyes can't. They melt into words and objects, ooze together into one
// eye and split again, leave the screen and peek back, roll, stack, drip, flatten into a scanning visor...
//
// Shapes are signed distance fields on the 128x64 screen (how far a point is from a shape's edge, < 0 inside), so
// two shapes can be blended into each other (a morph) or smooth-unioned (oozing). This is a line-for-line copy of
// web/face.js (TRICKS and the scene code), which draws the same frames smooth at any size for the dashboard and the
// mirror, and pixel for pixel in its OLED preview (web/tricks.html). Change one, change the other.
//
// No Arduino or display code in here: the face hands over where the eyes are each frame and gets back a 128x64
// picture (XBM bits) to put on the screen. That's also how it's tested off the robot.

namespace tricks {

// One eye's shape, centred on 0,0. As face.h's EyeShape, after blinks and pops: h is the height drawn.
struct EyeGeom {
  float w = 34, h = 34, rt = 12, rb = 12, st = 0, sb = 0, lid = 0, cheek = 0;
  int8_t inner = 1;      // +1: the inner edge is to the right (the left eye); -1 the right eye
  bool outline = false;  // drawn as an outline (packs with "outline")
  float wave = 0, wavePh = 0;  // a dripping top edge (the melt trick)
};

// Where an eye's pupil is, from the eye's centre (face.cpp drawEye works it out).
struct Pupil {
  bool has = false;
  float ox = 0, oy = 0, r = 4;     // centre, radius
  float roomX = 0, roomY = 0;      // how far it can move from the middle of what shows of the eye
  float vx = 0, vy = 0;            // the middle of what shows of the eye
  bool hl = false;                 // a highlight, a 2x2 square centred at hx, hy
  float hx = 0, hy = 0;
};

struct Eye {
  EyeGeom e;
  float cx = 0, cy = 0;
  Pupil pupil;
};

// The eyes as the face would draw them this frame.
struct Home {
  Eye L, R;
};

constexpr int kScreenW = 128;
constexpr int kScreenH = 64;

class EyeTricks {
 public:
  // Starts a trick: name from names(), arg its text / object / number (may be null). ms > 0 holds a trick that
  // holds (spell, icon, pupils, clock, scan, loading, listen) that long in all; ms < 0 holds it until stop(); 0 = its
  // own length. False if there's no such trick.
  bool start(const char* name, const char* arg, int32_t ms, uint32_t nowMs);
  // Ends a held trick (it plays its way out), or cuts any trick short now.
  void stop(uint32_t nowMs, bool now = false);
  // True while a trick is playing (and false once it's done).
  bool active(uint32_t nowMs);
  const char* playing() const;

  // The frame at nowMs: 128x64 XBM bits (16 bytes a row, lowest bit leftmost), ready for u8g2.drawXBM.
  // level: the voice / sound level 0..1 for listen, or < 0 for none.
  const uint8_t* render(const Home& home, uint32_t nowMs, float level = -1.0f);

  static int count();
  static const char* name(int i);
  static const char* about(int i);
  static int iconCount();
  static const char* iconName(int i);

 private:
  int trick_ = -1;
  uint32_t startMs_ = 0;
  float dur_ = 0;       // seconds; < 0 = held until stop()
  char text_[48] = "";  // spell / clock text
  uint8_t iconA_ = 0, iconB_ = 0;
  int count_ = 3;
  bool scroll_ = false;
  float cell_ = 2;
  uint8_t frame_[kScreenW * kScreenH / 8] = {0};
};

}  // namespace tricks
