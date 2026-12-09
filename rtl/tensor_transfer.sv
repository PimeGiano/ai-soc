`timescale 1ns / 1ps

// Explicit copies between equal offsets in two private address spaces.
// One outstanding word. A completed write commits the copy's progress.
module tensor_transfer (
	input wire clk, rst,
	input wire reg_valid,
	input wire [7:0] reg_addr,
	input wire [31:0] reg_wdata,
	input wire [3:0] reg_wstrb,
	output wire reg_ready,
	output reg [31:0] reg_rdata,
	output wire busy, irq,
	output wire cpu_valid, accel_valid,
	output wire [31:0] mem_addr, mem_wdata,
	output wire [3:0] cpu_wstrb, accel_wstrb,
	input wire cpu_ready, accel_ready,
	input wire [31:0] cpu_rdata, accel_rdata
);
`include "copy_spec.vh"
	reg [31:0] addr, length, cursor, remaining, word_data;
	typedef enum logic [1:0] {IDLE, READ_WORD, WRITE_WORD} state_t;
	state_t state;
	reg to_accel, done, error;
	wire write_word = state == WRITE_WORD;
	wire read_ready = to_accel ? cpu_ready : accel_ready;
	wire write_ready = to_accel ? accel_ready : cpu_ready;
	wire [3:0] strobe = remaining >= 4 ? 4'hf : 4'((5'b1 << remaining[1:0]) - 1'b1);
	wire valid = !rst && busy;

	assign busy = state != IDLE;
	assign irq = !busy && (done || error);
	assign reg_ready = !rst && reg_valid;
	// Each state uses exactly one bank.
	wire cpu_selected = to_accel != write_word;
	assign cpu_valid = valid && cpu_selected;
	assign accel_valid = valid && !cpu_selected;
	wire config_ok = addr[1:0] == 0 && length != 0 &&
		addr >= 32'h01010000 && {1'b0, addr} + {1'b0, length} <= 33'h04f00000;
	assign mem_addr = cursor;
	assign mem_wdata = write_word ? word_data : 32'b0;
	assign cpu_wstrb = write_word && cpu_selected ? strobe : 4'b0;
	assign accel_wstrb = write_word && !cpu_selected ? strobe : 4'b0;

	always @* begin
		case (reg_addr)
			COPY_REG_ADDR: reg_rdata = addr;
			COPY_REG_LENGTH: reg_rdata = length;
			COPY_REG_STATUS: reg_rdata = {29'b0, error, done, busy};
			default: reg_rdata = 0;
		endcase
	end

	always @(posedge clk) begin
		if (rst) begin
			state <= IDLE;
			addr <= 0;
			length <= 0;
			cursor <= 0;
			remaining <= 0;
			word_data <= 0;
			to_accel <= 0;
			done <= 0;
			error <= 0;
		end else begin
			case (state)
				READ_WORD:
					if (read_ready) begin
						word_data <= to_accel ? cpu_rdata : accel_rdata;
						state <= WRITE_WORD;
					end
				WRITE_WORD:
					if (write_ready) begin
						if (remaining <= 4) begin
							done <= 1;
							state <= IDLE;
						end else begin
							cursor <= cursor + 4;
							remaining <= remaining - 4;
							state <= READ_WORD;
						end
					end
				default: begin end
			endcase
			if (reg_ready && reg_wstrb != 0) begin
				if (reg_wstrb != 15 || busy)
					error <= 1;
				else case (reg_addr)
					COPY_REG_ADDR: addr <= reg_wdata;
					COPY_REG_LENGTH: length <= reg_wdata;
					COPY_REG_START: begin
						done <= 0;
						error <= reg_wdata > 1 || !config_ok;
						if (reg_wdata <= 1 && config_ok) begin
							cursor <= addr;
							remaining <= length;
							to_accel <= reg_wdata[0];
							state <= READ_WORD;
						end
					end
					COPY_REG_STATUS: begin
						if (reg_wdata[1]) done <= 0;
						if (reg_wdata[2]) error <= 0;
					end
					default: error <= 1;
				endcase
			end
		end
	end
endmodule
