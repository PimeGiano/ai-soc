`timescale 1ns / 1ps
module det_soc_top #(
	parameter ENABLE_ICACHE = 1,
	parameter ENABLE_PREFETCH = 1,
	parameter ENABLE_BANKED_GATHER = 1,
	parameter ENABLE_TILE_PAIR = 1,
	parameter ENABLE_PERSISTENT_WEIGHTS = 1
) (
	input wire clk, rst,
	output wire trap,
	output wire cpu_mem_valid,
	output wire [31:0] cpu_mem_addr, cpu_mem_wdata,
	output wire [3:0] cpu_mem_wstrb,
	input wire cpu_mem_ready,
	input wire [31:0] cpu_mem_rdata,
	output wire cpu_mem_instr, cpu_mem_copy,
	output wire accel_mem_valid,
	output wire [31:0] accel_mem_addr, accel_mem_wdata,
	output wire [3:0] accel_mem_wstrb,
	input wire accel_mem_ready,
	input wire [31:0] accel_mem_rdata,
	output wire [2:0] accel_mem_grant, job_busy, job_irq
);

	wire cv, cr, ci, cbv, cbr;
	wire [31:0] ca, cw, cd, cbd;
	wire [3:0] cs;
	wire conv_select = ca[31:8] == 24'h100001;
	wire pool_select = ca[31:8] == 24'h100002;
	wire copy_select = ca[31:8] == 24'h100003;
	wire rr, pool_rr, copy_rr, cpu_ready;
	wire [31:0] rd, pool_rd, copy_rd;

	wire dv, dr, pool_dv, pool_dr, copy_cv, copy_av, copy_cr, copy_ar;
	wire [31:0] da, dw, pool_da, pool_dw, copy_addr, copy_data;
	wire [3:0] ds, pool_ds, copy_cs, copy_as;
	wire [1:0] cpu_grant;
	/* verilator lint_off PINCONNECTEMPTY */
	picorv32 #(
		.ENABLE_FAST_MUL(1),
		.ENABLE_DIV(1),
		.ENABLE_COUNTERS(1),
		.ENABLE_IRQ(1),
		.MASKED_IRQ(32'hffffffc6),
		.LATCHED_IRQ(32'h00000001),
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
		.irq({26'b0, job_irq, 3'b0}),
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

	// Device registers are local to the CPU. Data move only via explicit copies.
	assign cbr = conv_select ? rr : pool_select ? pool_rr : copy_select ? (ca[7:0] == 8'h10 ? cbv && !rst : copy_rr) : cpu_ready;
	assign cbd = conv_select ? rd : pool_select ? pool_rd : copy_select ? (ca[7:0] == 8'h10 ? {29'b0, job_irq} : copy_rd) : cpu_mem_rdata;

	wire [1:0] cpu_requesters = {copy_cv, cbv && !conv_select && !pool_select && !copy_select};
	wire [2:0] accel_requesters = {copy_av, pool_dv, dv};

	native_arbiter #(.MASTERS(2)) cpu_arb (
		.clk(clk), .rst(rst),
		.m_valid(cpu_requesters),
		.m_addr({copy_addr, ca}), .m_wdata({copy_data, cw}), .m_wstrb({copy_cs, cs}),
		.m_ready({copy_cr, cpu_ready}), .grant(cpu_grant),
		.s_valid(cpu_mem_valid), .s_addr(cpu_mem_addr), .s_wdata(cpu_mem_wdata),
		.s_wstrb(cpu_mem_wstrb), .s_ready(cpu_mem_ready)
	);
	assign cpu_mem_copy = cpu_grant[1];
	assign cpu_mem_instr = cpu_grant[0] && ci;

	native_arbiter accel_arb (
		.clk(clk), .rst(rst),
		.m_valid(accel_requesters),
		.m_addr({copy_addr, pool_da, da}), .m_wdata({copy_data, pool_dw, dw}),
		.m_wstrb({copy_as, pool_ds, ds}), .m_ready({copy_ar, pool_dr, dr}),
		.grant(accel_mem_grant), .s_valid(accel_mem_valid), .s_addr(accel_mem_addr),
		.s_wdata(accel_mem_wdata), .s_wstrb(accel_mem_wstrb), .s_ready(accel_mem_ready)
	);

	tensor_transfer transfer (
		.clk(clk), .rst(rst), .reg_valid(cbv && copy_select && ca[7:0] != 8'h10),
		.reg_addr(ca[7:0]), .reg_wdata(cw), .reg_wstrb(cs),
		.reg_ready(copy_rr), .reg_rdata(copy_rd), .busy(job_busy[2]), .irq(job_irq[2]),
		.cpu_valid(copy_cv), .accel_valid(copy_av), .mem_addr(copy_addr), .mem_wdata(copy_data),
		.cpu_wstrb(copy_cs), .accel_wstrb(copy_as),
		.cpu_ready(copy_cr), .accel_ready(copy_ar), .cpu_rdata(cpu_mem_rdata),
		.accel_rdata(accel_mem_rdata)
	);

	det_accelerator #(
		.ENABLE_PREFETCH(ENABLE_PREFETCH),
		.ENABLE_BANKED_GATHER(ENABLE_BANKED_GATHER),
		.ENABLE_TILE_PAIR(ENABLE_TILE_PAIR),
		.ENABLE_PERSISTENT_WEIGHTS(ENABLE_PERSISTENT_WEIGHTS)
	) accel (
		.clk(clk),
		.rst(rst),
		.reg_valid(cbv && conv_select),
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
		.dma_rdata(accel_mem_rdata),
		.pool_reg_valid(cbv && pool_select),
		.pool_reg_ready(pool_rr),
		.pool_reg_rdata(pool_rd),
		.pool_dma_valid(pool_dv),
		.pool_dma_addr(pool_da),
		.pool_dma_wdata(pool_dw),
		.pool_dma_wstrb(pool_ds),
		.pool_dma_ready(pool_dr),
		.pool_dma_rdata(accel_mem_rdata),
		.irq(job_irq[1:0]),
		.busy(job_busy[1:0])
	);
endmodule
