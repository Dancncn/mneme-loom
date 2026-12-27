// Connects tb_scan_soc to Ramulator 2.1 through DPI. One 64-byte engine beat is
// two 32-byte LPDDR5 transactions. The controller may finish them in any order,
// while the engine expects data in request order, so beats wait here until every
// earlier beat has left. Eight page loads can be outstanding, so this reorder
// storage holds at most 128 beats. It is not part of the engine RTL.
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <deque>
#include <fstream>
#include <functional>
#include <memory>
#include <random>
#include <string>

#include "ramulator/base/config.h"
#include "ramulator/base/factory.h"
#include "ramulator/base/request.h"
#include "ramulator/frontend/i_frontend.h"
#include "ramulator/memory_system/i_memory_system.h"

namespace {

struct Beat {
  uint32_t address;
  int unsent = 2, missing = 2;
};
struct Transfer {
  uint64_t address;
  bool write;
};

Ramulator::IFrontEnd* frontend;
Ramulator::IMemorySystem* memory;
int ratio, load;                       // DRAM clocks per engine clock, percent of peak.
std::deque<std::shared_ptr<Beat>> beats;
std::deque<Transfer> traffic;          // Other masters on the same channel.
std::mt19937_64 rng;
bool turn;
uint64_t engine_bytes, other_bytes, clocks;

constexpr int TX = 32;                 // BL16 on a x16 channel.
constexpr int RUN = 256;               // Other masters move 256-byte blocks.
constexpr size_t OTHER_LIMIT = 64;     // They stall when this many transfers wait.
constexpr uint64_t OTHER_BASE = 1ull << 30;   // Upper half of the 2 GiB channel.

bool send(uint64_t address, bool write, std::function<void(Ramulator::Request&)> done) {
  using Type = Ramulator::Request::Type;
  return frontend->receive_external_requests(write ? Type::Write : Type::Read, address, 0,
                                             std::move(done), TX);
}

bool send_engine() {
  for (auto& beat : beats) {
    if (!beat->unsent) continue;
    std::shared_ptr<Beat> owner = beat;
    if (!send(uint64_t(beat->address) * 64 + (2 - beat->unsent) * TX, false,
              [owner](Ramulator::Request&) { owner->missing--; }))
      return false;
    beat->unsent--;
    engine_bytes += TX;
    return true;
  }
  return false;
}

bool send_other() {
  if (traffic.empty() || !send(traffic.front().address, traffic.front().write, nullptr)) return false;
  traffic.pop_front();
  other_bytes += TX;
  return true;
}

// One new block on average every RUN / (load * peak) clocks. Peak is 16 bytes per clock.
void generate() {
  if (!load || traffic.size() >= OTHER_LIMIT) return;
  const double chance = load / 100.0 * 16 / RUN;
  if (double(rng() >> 11) * 0x1p-53 >= chance) return;
  const uint64_t base = OTHER_BASE + (rng() >> 42) * RUN;
  const bool write = rng() % 3 == 0;
  for (int i = 0; i < RUN; i += TX) traffic.push_back({base + i, write});
}

}  // namespace

extern "C" void dram_open(const char* config, int clock_ratio, int seed) {
  auto parsed = Ramulator::Config::parse_config_file(config);
  frontend = Ramulator::Factory::create_frontend(parsed);
  memory = Ramulator::Factory::create_memory_system(parsed);
  frontend->connect_memory_system(memory);
  memory->connect_frontend(frontend);
  if (memory->get_tx_bytes() != TX) {
    std::fprintf(stderr, "Unexpected transaction size\n");
    std::exit(1);
  }
  ratio = clock_ratio;
  rng.seed(seed);
}

extern "C" void dram_load(int percent) { load = percent; }

extern "C" void dram_request(int address, int length) {
  for (int i = 0; i < length; i++) {
    beats.push_back(std::make_shared<Beat>());
    beats.back()->address = address + i;
  }
}

// Advances one engine clock. Returns the beat address to deliver, or -1.
extern "C" int dram_tick() {
  for (int i = 0; i < ratio; i++) {
    generate();
    // One request per DRAM clock enters the controller, alternating between masters.
    if (turn ? send_other() || send_engine() : send_engine() || send_other()) turn = !turn;
    memory->tick();
    clocks++;
  }
  if (beats.empty() || beats.front()->missing) return -1;
  const int address = beats.front()->address;
  beats.pop_front();
  return address;
}

extern "C" void dram_close(const char* path) {
  frontend->finalize();
  memory->finalize();
  std::ofstream out(path);
  out << "clocks: " << clocks << "\nengine_bytes: " << engine_bytes
      << "\nother_bytes: " << other_bytes << "\n";
  memory->update_stats_recursive();
  memory->print_stats(out);
}
