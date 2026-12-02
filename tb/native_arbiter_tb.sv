`timescale 1ns / 1ps
module native_arbiter_tb;
	logic clk = 0, rst = 1, ready = 0;
	logic [2:0] requests = 0;
	localparam [95:0] ADDR = {32'h100, 32'h200, 32'h300};
	localparam [95:0] DATA = {32'h3210, 32'h7654, 32'hba98};
	localparam [11:0] STRB = {4'hc, 4'h0, 4'hf};
	wire valid;
	wire [2:0] grant, completed;
	wire [31:0] addr, data;
	wire [3:0] strobe;

	native_arbiter dut (
		.clk(clk), .rst(rst),
		.m_valid(requests), .m_addr(ADDR), .m_wdata(DATA), .m_wstrb(STRB),
		.m_ready(completed), .grant(grant),
		.s_valid(valid), .s_addr(addr), .s_wdata(data), .s_wstrb(strobe), .s_ready(ready)
	);

	task automatic cycle(input int expected);
		logic [2:0] expected_grant;
		expected_grant = expected < 0 ? 3'b000 : 3'b001 << expected;
		#1;
		assert (valid == (expected >= 0) && grant == expected_grant &&
				completed == (ready ? expected_grant : 3'b000))
			else $fatal(1, "requests=%b grant=%b expected=%b completed=%b", requests, grant, expected_grant, completed);
		if (expected >= 0)
			assert (addr == ADDR[expected * 32 +: 32] && data == DATA[expected * 32 +: 32] &&
					strobe == STRB[expected * 4 +: 4])
				else $fatal(1, "incorrect payload for master %0d", expected);
		clk = 1;
		#1;
		clk = 0;
	endtask

	initial begin
		cycle(-1);
		rst = 0;
		requests = 3'b100;
		cycle(2);
		requests = 3'b111;
		repeat (3) cycle(2); // New requests cannot preempt the stalled pool request.
		ready = 1;
		cycle(2);
		repeat (3) begin
			cycle(0);
			cycle(1);
			cycle(2);
		end
		requests = 3'b101;
		repeat (3) begin
			cycle(0);
			cycle(2);
		end
		requests = 0;
		cycle(-1);
		ready = 0;
		requests = 3'b010;
		cycle(1);
		rst = 1;
		ready = 1;
		requests = 3'b111;
		cycle(-1);
		rst = 0;
		cycle(0);
		$display("Native arbiter PASS");
		$finish;
	end
endmodule
