`timescale 1ns / 1ps
module det_soc_top #(
	parameter ENABLE_ICACHE = 1,
	parameter ENABLE_PREFETCH = 1,
	parameter ENABLE_BANKED_GATHER = 1,
	parameter ENABLE_TILE_PAIR = 1
) (
	input wire clk, rst,
	output wire trap,
	output wire mem_valid,
	output wire [31:0] mem_addr, mem_wdata,
	output wire [3:0] mem_wstrb,
	input wire mem_ready,
	input wire [31:0] mem_rdata,
	output wire mem_dma, mem_instr
);

	wire cv, cr, ci, cbv, cbr;
	wire [31:0] ca, cw, cd, cbd;
	wire [3:0] cs;
	wire reg_select = ca[31:8] == 24'h100001;
	wire pool_select = ca[31:8] == 24'h100002;
	wire rr, pool_rr;
	wire [31:0] rd, pool_rd;

	wire dv, dr, pool_dv, pool_dr, cpu_mem_ready;
	wire [31:0] da, dw, pool_da, pool_dw;
	wire [3:0] ds, pool_ds;
	wire [2:0] mem_grant;
	/* verilator lint_off PINCONNECTEMPTY */
	picorv32 #(
		.ENABLE_FAST_MUL(1),
		.ENABLE_DIV(1),
		.ENABLE_COUNTERS(1),
		.ENABLE_IRQ(0),
		.COMPRESSED_ISA(0),
		.PROGADDR_RESET(0),
		.STACKADDR(32'h05000000)
	) cpu (
		.clk(clk),
		.resetn(!rst),
		.trap(trap),
		.mem_valid(cv),
		.mem_instr(ci),
		.mem_ready(cr),
		.mem_addr(ca),
		.mem_wdata(cw),
		.mem_wstrb(cs),
		.mem_rdata(cd),
		.mem_la_read(),
		.mem_la_write(),
		.mem_la_addr(),
		.mem_la_wdata(),
		.mem_la_wstrb(),
		.pcpi_valid(),
		.pcpi_insn(),
		.pcpi_rs1(),
		.pcpi_rs2(),
		.pcpi_wr(1'b0),
		.pcpi_rd(32'b0),
		.pcpi_wait(1'b0),
		.pcpi_ready(1'b0),
		.irq(32'b0),
		.eoi(),
		.trace_valid(),
		.trace_data()
	);
	/* verilator lint_on PINCONNECTEMPTY */
	generate
		if (ENABLE_ICACHE != 0) begin : cached_cpu

			instruction_cache icache (
				.clk(clk),
				.rst(rst),
				.cpu_valid(cv),
				.cpu_instr(ci),
				.cpu_addr(ca),
				.cpu_wstrb(cs),
				.cpu_ready(cr),
				.cpu_rdata(cd),
				.bus_valid(cbv),
				.bus_ready(cbr),
				.bus_rdata(cbd)
			);
		end else begin : uncached_cpu
			assign cbv = cv;
			assign cr = cbr;
			assign cd = cbd;
		end
	endgenerate

	// CPU CSR transactions complete locally and do not consume a memory grant.
	assign cbr = reg_select ? rr : (pool_select ? pool_rr : cpu_mem_ready);
	assign cbd = reg_select ? rd : (pool_select ? pool_rd : mem_rdata);

	native_arbiter arb (
		.clk(clk),
		.rst(rst),
		.m_valid({pool_dv, dv, cbv && !reg_select && !pool_select}),
		.m_addr({pool_da, da, ca}),
		.m_wdata({pool_dw, dw, cw}),
		.m_wstrb({pool_ds, ds, cs}),
		.m_ready({pool_dr, dr, cpu_mem_ready}),
		.grant(mem_grant),
		.s_valid(mem_valid),
		.s_addr(mem_addr),
		.s_wdata(mem_wdata),
		.s_wstrb(mem_wstrb),
		.s_ready(mem_ready)
	);

	assign mem_dma = |mem_grant[2:1];
	assign mem_instr = mem_grant[0] && ci;

	det_accelerator #(
		.ENABLE_PREFETCH(ENABLE_PREFETCH),
		.ENABLE_BANKED_GATHER(ENABLE_BANKED_GATHER),
		.ENABLE_TILE_PAIR(ENABLE_TILE_PAIR)
	) accel (
		.clk(clk),
		.rst(rst),
		.reg_valid(cbv && reg_select),
		.reg_addr(ca[7:0]),
		.reg_wdata(cw),
		.reg_wstrb(cs),
		.reg_ready(rr),
		.reg_rdata(rd),
		.dma_valid(dv),
		.dma_addr(da),
		.dma_wdata(dw),
		.dma_wstrb(ds),
		.dma_ready(dr),
		.dma_rdata(mem_rdata),
		.pool_reg_valid(cbv && pool_select),
		.pool_reg_ready(pool_rr),
		.pool_reg_rdata(pool_rd),
		.pool_dma_valid(pool_dv),
		.pool_dma_addr(pool_da),
		.pool_dma_wdata(pool_dw),
		.pool_dma_wstrb(pool_ds),
		.pool_dma_ready(pool_dr),
		.pool_dma_rdata(mem_rdata)
	);
endmodule
