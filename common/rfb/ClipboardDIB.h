// SPDX-License-Identifier: GPL-2.0-or-later
#ifndef RFB_CLIPBOARD_DIB_H
#define RFB_CLIPBOARD_DIB_H

#include <stddef.h>
#include <stdint.h>
#include <rfb/clipboardTypes.h>

namespace rfb {
  inline uint32_t dibWord(const uint8_t* p)
  {
    return p[0] | (p[1] << 8) | (p[2] << 16) | (uint32_t(p[3]) << 24);
  }

  // The caller has at least 124 bytes. Only accept packed 32-bit
  // BITMAPV5HEADER screenshots without palette or embedded profile.
  inline bool validClipboardDIB(const uint8_t* p, size_t length)
  {
    if (length < 124 || length > maxDIBBytes || dibWord(p) != 124 ||
        dibWord(p + 12) != 0x00200001 || dibWord(p + 16) != 3 ||
        dibWord(p + 32) || dibWord(p + 112) || dibWord(p + 116) ||
        dibWord(p + 40) != 0xff0000 || dibWord(p + 44) != 0xff00 ||
        dibWord(p + 48) != 0xff || dibWord(p + 52) != 0xff000000)
      return false;

    uint32_t width = dibWord(p + 4), height = dibWord(p + 8);
    if (!width || !height || width > maxDIBDimension || height > maxDIBDimension)
      return false;
    size_t pixels = size_t(width) * 4 * height;
    return pixels == length - 124 && dibWord(p + 20) == pixels;
  }
}
#endif
