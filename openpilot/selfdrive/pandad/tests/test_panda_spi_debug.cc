#include <algorithm>
#include "common/tests/native_test.h"
#include <cstdint>
#include <cstring>
#include <string>
#include <sys/file.h>
#include <sys/ioctl.h>
#include <linux/spi/spidev.h>
#include <time.h>
#include "common/timing.h"
#include "selfdrive/pandad/panda_comms.h"

static uint64_t clock_ns = 1000000000;
static unsigned polls = 0;
static uint8_t command = 0;
static uint32_t transaction = 0;
static bool debug_stall = false;
static bool busy = false;

extern "C" int __real_clock_gettime(clockid_t, struct timespec *);
extern "C" int __wrap_clock_gettime(clockid_t id, struct timespec *ts) {
  if (id != CLOCK_BOOTTIME) return __real_clock_gettime(id, ts);
  ts->tv_sec = clock_ns / 1000000000;
  ts->tv_nsec = clock_ns % 1000000000;
  return 0;
}
extern "C" int __real_open(const char *, int, ...);
extern "C" int __wrap_open(const char *name, int flags, ...) {
  CHECK(std::string(name) == "/dev/spidev0.0");
  return __real_open("/dev/null", flags);
}
extern "C" bool __wrap__ZN4util11file_existsERKNSt7__cxx1112basic_stringIcSt11char_traitsIcESaIcEEE(const std::string &name) {
  return name == "/dev/spidev0.0";
}
extern "C" int __wrap_flock(int, int op) {
  if (busy) {
    CHECK(op == (LOCK_EX | LOCK_NB));
    return -1;
  }
  return 0;
}
uint32_t crc(const uint8_t *data, size_t length) {
  uint32_t result = UINT32_MAX;
  for (size_t i = 0; i < length; ++i) {
    result ^= data[i];
    for (int bit = 0; bit < 8; ++bit) {
      result = (result >> 1) ^ ((result & 1) ? 0xEDB88320U : 0);
    }
  }
  return result ^ UINT32_MAX;
}
extern "C" int __wrap__ZN4util10safe_ioctlEimPvPKc(int, unsigned long request, void *data, const char *) {
  if (request != SPI_IOC_MESSAGE(1)) return 0;
  auto &io = *static_cast<spi_ioc_transfer *>(data);
  const auto *tx = reinterpret_cast<const uint8_t *>(io.tx_buf);
  auto *rx = reinterpret_cast<uint8_t *>(io.rx_buf);
  std::fill_n(rx, io.len, 0xff);
  if (tx[0] != 0xff) {
    command = tx[9];
    memcpy(&transaction, tx + 1, 4);
    rx[0] = 0x3c;
    return io.len;
  }
  ++polls;
  if (command == 0xb6 && debug_stall) {
    clock_ns += 300000;
    return io.len;
  }
  rx[0] = 0xc3;
  memcpy(rx + 1, &transaction, 4);
  const uint16_t length = command == 0xc3 ? 12 : 2;
  memcpy(rx + 5, &length, 2);
  std::fill_n(rx + 7, length, 0x5a);
  const uint32_t checksum = crc(rx, 7 + length);
  memcpy(rx + 7 + length, &checksum, 4);
  return io.len;
}

void test_debug_deadline() {
  PandaSpiHandle spi("");
  unsigned char data[64] = {};
  const unsigned start = polls;
  CHECK(spi.read_debug(data, sizeof(data), millis_since_boot() - 1.) < 0);
  CHECK(polls == start);
  busy = true;
  CHECK(spi.read_debug(data, sizeof(data), millis_since_boot() + 2.) < 0);
  CHECK(polls == start);
  busy = false;
  debug_stall = true;
  const double before = millis_since_boot();
  CHECK(spi.read_debug(data, sizeof(data), before + 2.) < 0);
  CHECK(polls - start == 7 && millis_since_boot() - before <= 2.31);
  CHECK(spi.connected && spi.comms_healthy);
  debug_stall = false;
  CHECK(spi.control_read(0xc1, 0, 0, data, sizeof(data)) == 2);
  CHECK(spi.read_debug(data, sizeof(data), millis_since_boot() + 2.) == 2);
  CHECK(data[0] == 0x5a && spi.comms_healthy);
}

int main() { return run_native_test(test_debug_deadline); }
