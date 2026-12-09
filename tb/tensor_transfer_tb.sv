`timescale 1ns / 1ps
module tensor_transfer_tb;
	logic clk = 0, rst = 1;
	logic reg_valid = 0, cpu_ready = 0, accel_ready = 0;
	logic [7:0] reg_addr = 0;
	logic [31:0] reg_wdata = 0;
	logic [3:0] reg_wstrb = 0;
	wire reg_ready, busy, irq, cpu_valid, accel_valid;
	wire [31:0] reg_rdata, mem_addr, mem_wdata;
	wire [3:0] cpu_wstrb, accel_wstrb;
	localparam [31:0] START = 32'h01010000;

	tensor_transfer dut (
		.clk(clk), .rst(rst), .reg_valid(reg_valid), .reg_addr(reg_addr),
		.reg_wdata(reg_wdata), .reg_wstrb(reg_wstrb), .reg_ready(reg_ready), .reg_rdata(reg_rdata),
		.busy(busy), .irq(irq), .cpu_valid(cpu_valid), .accel_valid(accel_valid),
		.mem_addr(mem_addr), .mem_wdata(mem_wdata), .cpu_wstrb(cpu_wstrb), .accel_wstrb(accel_wstrb),
		.cpu_ready(cpu_ready), .accel_ready(accel_ready),
		.cpu_rdata(32'h12345678), .accel_rdata(32'hfedcba98)
	);

	task automatic tick;
		#1; clk = 1;
		#1; clk = 0;
	endtask

	task automatic write_reg(input logic [7:0] addr, input logic [31:0] data);
		reg_valid = 1;
		reg_addr = addr;
		reg_wdata = data;
		reg_wstrb = 15;
		#1;
		assert (reg_ready) else $fatal;
		tick();
		reg_valid = 0;
	endtask

	task automatic expect_request(input logic cpu, input logic [31:0] addr,
		input logic [31:0] data, input logic [3:0] strobe);
		#1;
		assert (busy && !irq && cpu_valid == cpu && accel_valid != cpu &&
			mem_addr == addr && mem_wdata == data &&
			cpu_wstrb == (cpu ? strobe : 4'b0) && accel_wstrb == (cpu ? 4'b0 : strobe))
			else $fatal(1, "incorrect request at %x", addr);
	endtask

	initial begin
		tick(); rst = 0;
		write_reg(0, START);
		write_reg(4, 5);
		write_reg(8, 1);
		for (int i = 0; i < 2; i++) begin
			expect_request(1, START + 4*i, 0, 0);
			tick();
			expect_request(1, START + 4*i, 0, 0);
			cpu_ready = 1;
			tick(); cpu_ready = 0;
			expect_request(0, START + 4*i, 32'h12345678, i == 0 ? 4'hf : 4'h1);
			tick();
			expect_request(0, START + 4*i, 32'h12345678, i == 0 ? 4'hf : 4'h1);
			accel_ready = 1;
			tick(); accel_ready = 0;
		end
		reg_addr = 12;
		#1;
		assert (irq && reg_rdata == 2) else $fatal;
		write_reg(12, 2);
		#1;
		assert (!irq) else $fatal;

		write_reg(4, 0);
		write_reg(8, 0);
		reg_addr = 12;
		#1;
		assert (irq && !busy && reg_rdata == 4 && !cpu_valid && !accel_valid) else $fatal;
		write_reg(12, 4);
		write_reg(4, 3);
		write_reg(8, 0);
		expect_request(0, START, 0, 0);
		accel_ready = 1;
		tick(); accel_ready = 0;
		expect_request(1, START, 32'hfedcba98, 4'h7);
		rst = 1;
		tick(); rst = 0;
		#1;
		assert (!irq && !busy && !cpu_valid && !accel_valid) else $fatal;
		$display("Tensor transfer PASS both directions, tails, wait, invalid command, reset");
		$finish;
	end
endmodule
