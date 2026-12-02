`timescale 1ns / 1ps
// Round robin among three native masters. Hold the grant through backpressure.
module native_arbiter (
	input wire clk, rst,
	input wire [2:0] m_valid,
	input wire [95:0] m_addr, m_wdata,
	input wire [11:0] m_wstrb,
	output wire [2:0] m_ready, grant,
	output wire s_valid,
	output wire [31:0] s_addr, s_wdata,
	output wire [3:0] s_wstrb,
	input wire s_ready
);
	reg locked;
	reg [1:0] owner, last_owner, selected;

	always @* begin
		selected = owner;
		if (!locked) begin
			case (last_owner)
				2'd0: selected = m_valid[1] ? 2'd1 : (m_valid[2] ? 2'd2 : 2'd0);
				2'd1: selected = m_valid[2] ? 2'd2 : (m_valid[0] ? 2'd0 : 2'd1);
				default: selected = m_valid[0] ? 2'd0 : (m_valid[1] ? 2'd1 : 2'd2);
			endcase
		end
	end

	assign s_valid = !rst && m_valid[selected];
	assign grant = s_valid ? (3'b001 << selected) : 3'b000;
	assign m_ready = grant & {3{s_ready}};
	assign s_addr = m_addr[selected * 32 +: 32];
	assign s_wdata = m_wdata[selected * 32 +: 32];
	assign s_wstrb = m_wstrb[selected * 4 +: 4];

	always @(posedge clk) begin
		if (rst) begin
			locked <= 0;
			owner <= 0;
			last_owner <= 2'd2;
		end else if (s_valid) begin
			locked <= !s_ready;
			if (s_ready)
				last_owner <= selected;
			else
				owner <= selected;
		end
	end
endmodule
