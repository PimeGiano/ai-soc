`timescale 1ns / 1ps
// Each memory port has its own round robin. Lock the grant under backpressure.
module native_arbiter #(
	parameter integer MASTERS = 3,
	localparam integer INDEX_WIDTH = $clog2(MASTERS)
) (
	input wire clk, rst,
	input wire [MASTERS-1:0] m_valid,
	input wire [MASTERS*32-1:0] m_addr, m_wdata,
	input wire [MASTERS*4-1:0] m_wstrb,
	output wire [MASTERS-1:0] m_ready, grant,
	output wire s_valid,
	output wire [31:0] s_addr, s_wdata,
	output wire [3:0] s_wstrb,
	input wire s_ready
);
	reg locked;
	reg [INDEX_WIDTH-1:0] owner, last_owner, selected;
	integer candidate;

	always @* begin
		selected = owner;
		candidate = 0;
		if (!locked) begin
			selected = last_owner;
			for (integer offset = MASTERS-1; offset > 0; offset = offset - 1) begin
				candidate = int'(last_owner) + offset;
				if (candidate >= MASTERS)
					candidate = candidate - MASTERS;
				if (m_valid[candidate])
					selected = INDEX_WIDTH'(candidate);
			end
		end
	end

	assign s_valid = !rst && m_valid[selected];
	assign grant = s_valid ? (MASTERS'(1) << selected) : '0;
	assign m_ready = grant & {MASTERS{s_ready}};
	assign s_addr = m_addr[selected * 32 +: 32];
	assign s_wdata = m_wdata[selected * 32 +: 32];
	assign s_wstrb = m_wstrb[selected * 4 +: 4];

	always @(posedge clk) begin
		if (rst) begin
			locked <= 0;
			owner <= 0;
			last_owner <= INDEX_WIDTH'(MASTERS-1);
		end else if (s_valid) begin
			locked <= !s_ready;
			if (s_ready)
				last_owner <= selected;
			else
				owner <= selected;
		end
	end
endmodule
