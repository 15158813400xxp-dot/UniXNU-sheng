// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host unit tests for runtime-only UFS WriteBooster descriptor validation, health guards, and flag sequencing.
#include "../WriteBooster.h"
#include <cassert>
#include <cstdio>
#include <cstring>
#include <vector>

static std::vector<uint8_t> makeDeviceDesc (uint16_t spec, uint32_t features, uint8_t preserve, uint8_t type, uint32_t units)
{
  std::vector<uint8_t> d (0x59, 0);
  d[0] = 0x59;
  d[1] = 0x00;
  d[0x10] = static_cast<uint8_t> (spec >> 8);
  d[0x11] = static_cast<uint8_t> (spec & 0xff);
  d[0x4f] = static_cast<uint8_t> (features >> 24);
  d[0x50] = static_cast<uint8_t> (features >> 16);
  d[0x51] = static_cast<uint8_t> (features >> 8);
  d[0x52] = static_cast<uint8_t> (features);
  d[0x53] = preserve;
  d[0x54] = type;
  d[0x55] = static_cast<uint8_t> (units >> 24);
  d[0x56] = static_cast<uint8_t> (units >> 16);
  d[0x57] = static_cast<uint8_t> (units >> 8);
  d[0x58] = static_cast<uint8_t> (units);
  return d;
}

int main ()
{
  // Flag whitelist: strictly runtime flags 0x0e, 0x0f, 0x10.
  for (unsigned idn = 0; idn < 256; ++idn) {
    const bool expected = (idn == 0x0e || idn == 0x0f || idn == 0x10);
    assert (ufsWbFlagAllowed (static_cast<uint8_t> (idn)) == expected);
  }

  // Descriptor parsing & eligibility.
  {
    auto d = makeDeviceDesc (0x0400, 0x100, 1, 1, 512);
    UfsWbDescriptorInfo info;
    assert (ufsWbParseDeviceDesc (d.data (), static_cast<uint32_t> (d.size ()), &info));
    assert (info.specVersion == 0x0400 && info.features == 0x100 && info.preserveUserSpace == 1 &&
            info.bufferType == 1 && info.sharedAllocUnits == 512);
    assert (ufsWbDescriptorEligible (info));

    // UFS 2.2 also supported; UFS 3.0 rejected.
    auto d22 = makeDeviceDesc (0x0220, 0x100, 1, 1, 64);
    assert (ufsWbParseDeviceDesc (d22.data (), static_cast<uint32_t> (d22.size ()), &info));
    auto d30 = makeDeviceDesc (0x0300, 0x100, 1, 1, 64);
    assert (!ufsWbParseDeviceDesc (d30.data (), static_cast<uint32_t> (d30.size ()), &info));

    // Short descriptor or wrong IDN rejected.
    assert (!ufsWbParseDeviceDesc (d.data (), 0x58, &info));
    auto badIdn = d;
    badIdn[1] = 0x01;
    assert (!ufsWbParseDeviceDesc (badIdn.data (), static_cast<uint32_t> (badIdn.size ()), &info));

    // Non-shared or non-preserve or zero-unit or missing feature bit is ineligible.
    for (auto &bad : {
      makeDeviceDesc (0x0400, 0x000, 1, 1, 512), // feature bit missing
      makeDeviceDesc (0x0400, 0x100, 0, 1, 512), // preserveUserSpace != 1
      makeDeviceDesc (0x0400, 0x100, 1, 0, 512), // dedicated LU buffer != shared (1)
      makeDeviceDesc (0x0400, 0x100, 1, 1, 0),   // zero alloc units
    }) {
      assert (ufsWbParseDeviceDesc (bad.data (), static_cast<uint32_t> (bad.size ()), &info));
      assert (!ufsWbDescriptorEligible (info));
    }
  }

  // Health validation.
  assert (ufsWbHealthValid (1, 10, 512, 512));
  assert (ufsWbHealthValid (10, 0, 0, 512));
  assert (!ufsWbHealthValid (0, 10, 512, 512));    // unknown life
  assert (!ufsWbHealthValid (0x0b, 10, 512, 512)); // end-of-life
  assert (!ufsWbHealthValid (5, 11, 512, 512));    // available > 10
  assert (!ufsWbHealthValid (5, 10, 513, 512));    // current > allocUnits

  // Boot-arg kill-switch skips all queries cleanly.
  {
    uint64_t report[12] = {};
    unsigned calls = 0;
    ufsWbConfigure (
      report, false,
      [&] (uint8_t *, uint32_t, uint32_t *) { ++calls; return 0; },
      [&] (uint8_t, uint32_t *) { ++calls; return 0; },
      [&] (uint8_t, uint32_t *) { ++calls; return 0; },
      [&] (uint8_t) { ++calls; return 0; });
    assert (report[0] == kUfsWbStateDisabled && calls == 0);
  }

  // Full enable flow: verifies Linux ordering (0x0e -> 0x10 -> 0x0f), flag readback, and post-enable size re-read.
  {
    auto desc = makeDeviceDesc (0x0400, 0x100, 1, 1, 256);
    uint32_t flags[3] = { 0, 0, 0 };
    uint32_t current = 0;
    std::vector<uint8_t> setOrder;
    uint64_t report[12] = {};
    ufsWbConfigure (
      report, true,
      [&] (uint8_t *dst, uint32_t cap, uint32_t *len) {
        assert (cap >= desc.size ());
        memcpy (dst, desc.data (), desc.size ());
        *len = static_cast<uint32_t> (desc.size ());
        return 0;
      },
      [&] (uint8_t idn, uint32_t *val) {
        if (idn == kUfsWbAttrLifeTimeEst) *val = 2;
        else if (idn == kUfsWbAttrAvailableSize) *val = 10;
        else if (idn == kUfsWbAttrCurrentSize) *val = current;
        else assert (false);
        return 0;
      },
      [&] (uint8_t idn, uint32_t *val) {
        assert (ufsWbFlagAllowed (idn));
        *val = flags[idn - kUfsWbFlagEnable];
        return 0;
      },
      [&] (uint8_t idn) {
        assert (ufsWbFlagAllowed (idn));
        setOrder.push_back (idn);
        flags[idn - kUfsWbFlagEnable] = 1;
        if (idn == kUfsWbFlagEnable) current = 256; // buffer becomes active on enable
        return 0;
      });
    assert (report[0] == kUfsWbStateEnabled);
    assert (setOrder == (std::vector<uint8_t> { 0x0e, 0x10, 0x0f }));
    assert (report[6] == 0 && report[7] == 7 && report[8] == 3 && report[10] == 256 && report[11] == 1);
  }

  // Already-enabled flags are preserved without redundant SET_FLAG calls.
  {
    auto desc = makeDeviceDesc (0x0310, 0x100, 1, 1, 128);
    uint32_t flags[3] = { 1, 0, 1 };
    std::vector<uint8_t> setOrder;
    uint64_t report[12] = {};
    ufsWbConfigure (
      report, true,
      [&] (uint8_t *dst, uint32_t, uint32_t *len) { memcpy (dst, desc.data (), desc.size ()); *len = static_cast<uint32_t> (desc.size ()); return 0; },
      [&] (uint8_t idn, uint32_t *val) { *val = (idn == kUfsWbAttrCurrentSize) ? 128 : 3; return 0; },
      [&] (uint8_t idn, uint32_t *val) { *val = flags[idn - kUfsWbFlagEnable]; return 0; },
      [&] (uint8_t idn) { setOrder.push_back (idn); flags[idn - kUfsWbFlagEnable] = 1; return 0; });
    assert (report[0] == kUfsWbStateEnabled);
    assert (setOrder == (std::vector<uint8_t> { 0x0f }));
    assert (report[6] == 0x5 && report[7] == 0x7 && report[8] == 1);
  }

  // Unhealthy lifetime (0x0b) skips without setting any flag.
  {
    auto desc = makeDeviceDesc (0x0400, 0x100, 1, 1, 256);
    unsigned sets = 0;
    uint64_t report[12] = {};
    ufsWbConfigure (
      report, true,
      [&] (uint8_t *dst, uint32_t, uint32_t *len) { memcpy (dst, desc.data (), desc.size ()); *len = static_cast<uint32_t> (desc.size ()); return 0; },
      [&] (uint8_t idn, uint32_t *val) { *val = (idn == kUfsWbAttrLifeTimeEst) ? 0x0b : 5; return 0; },
      [&] (uint8_t, uint32_t *val) { *val = 0; return 0; },
      [&] (uint8_t) { ++sets; return 0; });
    assert (report[0] == kUfsWbStateSkipped && sets == 0);
  }

  // Flag readback mismatch reports error cleanly.
  {
    auto desc = makeDeviceDesc (0x0400, 0x100, 1, 1, 256);
    uint64_t report[12] = {};
    ufsWbConfigure (
      report, true,
      [&] (uint8_t *dst, uint32_t, uint32_t *len) { memcpy (dst, desc.data (), desc.size ()); *len = static_cast<uint32_t> (desc.size ()); return 0; },
      [&] (uint8_t idn, uint32_t *val) { *val = (idn == kUfsWbAttrCurrentSize) ? 256 : 2; return 0; },
      [&] (uint8_t, uint32_t *val) { *val = 0; return 0; }, // stays 0 even after SET_FLAG
      [&] (uint8_t) { return 0; });
    assert (report[0] == kUfsWbStateError && report[8] == 1);
  }

  puts ("PASS: WriteBooster descriptor validation, health guards, flag whitelist, enable ordering, and boot-arg kill-switch");
  return 0;
}
