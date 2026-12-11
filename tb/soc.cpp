#include "Vdet_soc_top.h"
#include "Vdet_soc_top___024root.h"
#include "verilated.h"
#include "memory.hpp"
#include <random>
#include <chrono>

struct Counts {
	uint64_t reads = 0, writes = 0, read_bytes = 0, write_bytes = 0;

	void add(uint8_t strobe)
	{
		if (strobe) {
			++writes;
			write_bytes += __builtin_popcount(unsigned(strobe));
		} else {
			++reads;
			read_bytes += 4;
		}
	}
};

struct Request {
	uint32_t addr, data;
	uint8_t strobe;

	bool operator==(const Request &other) const
	{
		return addr == other.addr && data == other.data && strobe == other.strobe;
	}
};

struct Port {
	int left = -1;
	Request held{};

	bool ready(bool valid, Request request, int delay, std::mt19937 &rng)
	{
		if (!valid) {
			if (left >= 0)
				throw std::runtime_error("memory request dropped under backpressure");
			return false;
		}
		if (left < 0) {
			held = request;
			left = int(rng() % (delay + 1));
		} else if (!(held == request))
			throw std::runtime_error("memory payload changed under backpressure");
		return left-- == 0;
	}
};

struct Region {
	uint32_t id;
	uint64_t start;
	Counts cpu_data, cpu_instr, conv, pool, copy_cpu, copy_accel;
	uint64_t waitirq = 0, waitirq_with_job = 0, mmio_status_reads = 0, mmio_all = 0;
	uint64_t cpu_port_wait = 0, accel_port_wait = 0, both_ports_complete = 0, mac = 0, prefetch_wait = 0;
	uint64_t cpu_contended = 0, accel_contended = 0;
	std::array<uint64_t, 8> busy{};
	std::array<uint64_t, 6> phases{};

	void report(uint64_t cycles) const
	{
		auto bus = [](const char *name, Counts c) {
			std::cout << ",\"" << name << "\":{\"reads\":" << c.reads << ",\"writes\":" << c.writes
					  << ",\"read_bytes\":" << c.read_bytes << ",\"write_bytes\":" << c.write_bytes << "}";
		};
		std::cout << "ROI {\"id\":" << id << ",\"cycles\":" << cycles - start;
		bus("cpu_data", cpu_data);
		bus("cpu_instr", cpu_instr);
		bus("dma", {conv.reads + pool.reads, conv.writes + pool.writes,
			conv.read_bytes + pool.read_bytes, conv.write_bytes + pool.write_bytes});
		bus("conv_dma", conv);
		bus("pool_dma", pool);
		bus("copy_cpu_port", copy_cpu);
		bus("copy_accel_port", copy_accel);
		std::cout << ",\"waitirq\":" << waitirq << ",\"waitirq_with_job\":" << waitirq_with_job
				  << ",\"mmio_status_reads\":" << mmio_status_reads << ",\"mmio_all\":" << mmio_all
				  << ",\"cpu_port_wait\":" << cpu_port_wait << ",\"accel_port_wait\":" << accel_port_wait
				  << ",\"both_ports_complete\":" << both_ports_complete
				  << ",\"cpu_contended\":" << cpu_contended << ",\"accel_contended\":" << accel_contended
				  << ",\"mac\":" << mac << ",\"prefetch_wait\":" << prefetch_wait;
		auto counters = [](const char *name, const auto &values) {
			std::cout << ",\"" << name << "\":[";
			for (size_t i = 0; i < values.size(); ++i)
				std::cout << (i ? "," : "") << values[i];
			std::cout << "]";
		};
		counters("busy_mask_cycles", busy);
		counters("conv_phase_cycles", phases);
		std::cout << "}\n";
	}
};

int main(int argc, char **argv)
{
	try {
		Verilated::commandArgs(argc, argv);
		if (argc < 5)
			throw std::runtime_error(
				"usage: model.mem firmware.bin checks.txt boxes.bin [accel_delay] [profile=0..3] [cpu_delay=0] [irq|poll]");
		Vdet_soc_top t;
		const auto &rtl = *t.rootp;
		Memory cpu_mem, accel_mem;
		cpu_mem.load(argv[1], ImageBank::cpu);
		accel_mem.load(argv[1], ImageBank::accel);
		std::ifstream firmware(argv[2], std::ios::binary);
		if (!firmware)
			throw std::runtime_error("open firmware");
		firmware.read((char *)cpu_mem.code.data(), cpu_mem.code.size());
		int delay = argc > 5 ? std::stoi(argv[5]) : 0;
		int profile = argc > 6 ? std::stoi(argv[6]) : 0;
		int cpu_delay = argc > 7 ? std::stoi(argv[7]) : 0;
		std::string wait_mode = argc > 8 ? argv[8] : "irq";
		if (profile < 0 || profile > 3 || delay < 0 || cpu_delay < 0 ||
			(wait_mode != "irq" && wait_mode != "poll"))
			throw std::runtime_error("invalid profile, delay, or wait mode");
		const bool batch = cpu_mem.read(0x01008000) == 0x50495045u;
		if (!batch) {
			cpu_mem.write(0x01008000 + 28, profile, 15);
			cpu_mem.write(0x01008000 + 32, wait_mode == "poll", 15);
		}
		struct HeadCheck { unsigned frame, addr, size; std::string file; };
		std::vector<HeadCheck> head_checks;
		size_t checked = 0;
		if (batch && std::string(argv[3]) != "-") {
			std::ifstream input(argv[3]);
			HeadCheck ref;
			while (input >> ref.frame >> ref.addr >> ref.size >> ref.file)
				head_checks.push_back(ref);
			if (!input.eof() || head_checks.empty())
				throw std::runtime_error("invalid batch head checks");
		}

		unsigned last_state = 256;

		std::mt19937 cpu_rng(20261029), accel_rng(20261028);
		uint64_t cycles = 0;
		Port cpu_port, accel_port;
		std::vector<Region> regions;
		bool finished = false;

		auto tick = [&]() {
			t.clk = 0;
			t.cpu_mem_ready = 0;
			t.accel_mem_ready = 0;
			t.eval();
			Request c{t.cpu_mem_addr, t.cpu_mem_wdata, t.cpu_mem_wstrb};
			Request a{t.accel_mem_addr, t.accel_mem_wdata, t.accel_mem_wstrb};
			bool c_access = cpu_port.ready(t.cpu_mem_valid, c, cpu_delay, cpu_rng);
			bool a_access = accel_port.ready(t.accel_mem_valid, a, delay, accel_rng);
			if (c_access) {
				t.cpu_mem_ready = 1;
				t.cpu_mem_rdata = c.addr >= 0x20000000 ? 0 : cpu_mem.read(c.addr);
			}
			if (a_access) {
				if (a.addr < 0x01000000 || a.addr >= 0x05000000)
					throw std::runtime_error("DMA accessed outside accelerator bank");
				t.accel_mem_ready = 1;
				t.accel_mem_rdata = accel_mem.read(a.addr);
			}
			t.eval();

			bool marker = c_access && c.strobe && c.addr == 0x20000008;
			bool trace = batch && c_access && c.strobe && c.addr == 0x2000000c;
			uint32_t csr = rtl.det_soc_top__DOT__ca;
			bool mmio = rtl.det_soc_top__DOT__cbv && rtl.det_soc_top__DOT__cbr &&
				csr >= 0x10000100 && csr < 0x10000400;
			bool status = mmio && rtl.det_soc_top__DOT__cs == 0 &&
				(csr == 0x10000104 || csr == 0x1000021c || csr == 0x1000030c);
			bool asleep = rtl.det_soc_top__DOT__cpu__DOT__do_waitirq;
			if (batch) {
				unsigned state = t.job_busy | (unsigned(t.job_irq) << 3) | (unsigned(asleep) << 6);
				if (state != last_state) {
					std::cout << "STATE " << cycles << ' ' << state << '\n';
					last_state = state;
				}
				if (trace)
					std::cout << "EVENT " << cycles << ' ' << (c.data & 255) << ' ' << (c.data >> 8) << '\n';
			}
			if (trace && (c.data & 255) == 6) {
				while (checked < head_checks.size() && head_checks[checked].frame == c.data >> 8) {
					const auto &ref = head_checks[checked++];
					cpu_mem.compare(ref.addr, ref.size, ref.file);
					std::cout << "HEAD PASS " << ref.frame << ' ' << ref.addr << ' ' << ref.size << '\n';
				}
			}

			for (auto &r : regions) {
				r.cpu_contended += rtl.det_soc_top__DOT__cpu_requesters == 3;
				r.accel_contended += __builtin_popcount(unsigned(rtl.det_soc_top__DOT__accel_requesters)) > 1;
				if (c_access && !marker && !trace)
					(t.cpu_mem_copy ? r.copy_cpu : t.cpu_mem_instr ? r.cpu_instr : r.cpu_data).add(c.strobe);
				if (a_access)
					(t.accel_mem_grant == 1 ? r.conv : t.accel_mem_grant == 2 ? r.pool : r.copy_accel).add(a.strobe);
				++r.busy[t.job_busy];
				r.waitirq += asleep;
				r.waitirq_with_job += asleep && t.job_busy;
				r.mmio_status_reads += status;
				r.mmio_all += mmio;
				r.cpu_port_wait += t.cpu_mem_valid && !c_access;
				r.accel_port_wait += t.accel_mem_valid && !a_access;
				r.both_ports_complete += c_access && a_access;
				if (t.job_busy & 1) {
					++r.phases[rtl.det_soc_top__DOT__accel__DOT__conv_engine__DOT__phase];
					r.mac += rtl.det_soc_top__DOT__accel__DOT__conv_engine__DOT__core_step;
					r.prefetch_wait += rtl.det_soc_top__DOT__accel__DOT__conv_engine__DOT__advance_pending &&
						!rtl.det_soc_top__DOT__accel__DOT__conv_engine__DOT__prefetch_done;
				}
			}

			if (a_access && a.strobe)
				accel_mem.write(a.addr, a.data, a.strobe);
			if (marker) {
				uint32_t id = c.data & 65535;
				if (c.data & 0x80000000) {
					Region r{};
					r.start = cycles;
					r.id = id;
					regions.push_back(r);
				} else {
					if (regions.empty() || regions.back().id != id)
						throw std::runtime_error("ROI end mismatch");
					regions.back().report(cycles);
					regions.pop_back();
				}
			} else if (c_access && c.strobe && !trace) {
				if (c.addr == 0x20000000)
					std::cout << char(c.data & 255) << std::flush;
				else if (c.addr == 0x20000004) {
					if (c.data != 1)
						throw std::runtime_error("firmware FAIL exit");
					finished = true;
				} else
					cpu_mem.write(c.addr, c.data, c.strobe);
			}

			t.clk = 1;
			t.eval();
			if (t.trap)
				throw std::runtime_error("CPU trap");
			if (++cycles > 100000000000ULL)
				throw std::runtime_error("watchdog");
		};
		t.rst = 1;
		for (int i = 0; i < 5; i++)
			tick();
		t.rst = 0;
		auto wall = std::chrono::steady_clock::now();
		while (!finished)
			tick();
		if (!regions.empty())
			throw std::runtime_error("unclosed ROI");
		if (batch) {
			if (checked != head_checks.size()) throw std::runtime_error("missing head checks");
			uint32_t frames = cpu_mem.read(0x01008004), table = cpu_mem.read(0x01008008);
			std::ofstream output(argv[4], std::ios::binary);
			for (uint32_t i = 0; i < frames; ++i) {
				uint32_t addr = cpu_mem.read(table + i * 16 + 12);
				if (cpu_mem.read(addr) > 100)
					throw std::runtime_error("invalid batch box count");
				for (unsigned j = 0; j < 2404; ++j)
					output.put(char(cpu_mem.at(addr + j)));
			}
			if (!output) throw std::runtime_error("write batch boxes");
			std::cout << "DETECTION BATCH PASS frames=" << frames << " cycles=" << cycles << '\n';
			t.final();
			return 0;
		}

		std::ifstream checks(argv[3]);
		if (!checks)
			throw std::runtime_error("open checks");
		uint32_t addr, n;
		std::string ref;
		unsigned layers = 0;
		while (checks >> addr >> n >> ref) {
			cpu_mem.compare(addr, n, ref);
			++layers;
		}
		uint32_t ba = cpu_mem.read(0x01008000 + 24), nb = cpu_mem.read(ba);
		if (nb > 100)
			throw std::runtime_error("invalid box count");
		std::ofstream boxes(argv[4], std::ios::binary);
		for (uint32_t i = 0; i < 4 + nb * 24; i++)
			boxes.put(char(cpu_mem.at(ba + i)));
		std::cout << "DETECTION SOC PASS layers=" << layers << " boxes=" << nb
				  << " cycles=" << cycles << " wall_s="
				  << std::chrono::duration<double>(std::chrono::steady_clock::now() - wall).count()
				  << "\n";
		t.final();
		return 0;
	} catch (const std::exception &e) {
		std::cerr << "FAIL " << e.what() << "\n";
		return 1;
	}
}
