`timescale 1ns / 1ps
module det_conv_datapath #(
	parameter ENABLE_TILE_PAIR = 1,
	localparam P_ADDR_WIDTH = ENABLE_TILE_PAIR != 0 ? 11 : 10
) (
	input wire clk, rst, clear, restore, step,
	input wire [3:0] ri,
	input wire signed [31:0] restore_data,
	input wire [31:0] avec, bvec,
	input wire [639:0] quant_params,
	input wire p_save, result_save, pool_accumulate,
	input wire [P_ADDR_WIDTH-1:0] p_read_index, p_write_index,
	input wire [7:0] output_index,
	input wire [1:0] result_lane,
	output wire signed [31:0] p_read_data,
	output wire [31:0] output_word,
	output wire bias_overflow
);

	wire [31:0] qp[0:19];
	for (genvar i = 0; i < 20; i = i + 1) begin : unpack_qp
		assign qp[i] = quant_params[32 * i +: 32];
	end

	// P capacity bounds each tile to 1024 values, or 256 packed INT8 words.
	reg [31:0] obuf[0:255];
	reg signed [31:0] psum[0:(1 << P_ADDR_WIDTH)-1];
	wire signed [31:0] core_result;
	conv_core core (
		.clk(clk),
		.rst(rst),
		.clear(clear),
		.restore(restore),
		.index(ri),
		.restore_data(restore_data),
		.step(step),
		.a_vector(avec),
		.b_vector(bvec),
		.result(core_result)
	);
	wire signed [63:0] biased = $signed({{32{core_result[31]}}, core_result}) +
								$signed({{32{qp[int'(ri[1:0]) * 5][31]}}, qp[int'(ri[1:0]) * 5]});
	wire [30:0] qmult = biased < 0 ? qp[int'(ri[1:0]) * 5 + 3][30:0] : qp[int'(ri[1:0]) * 5 + 1][30:0];
	wire [5:0] qshift = biased < 0 ? qp[int'(ri[1:0]) * 5 + 4][5:0] : qp[int'(ri[1:0]) * 5 + 2][5:0];
	wire signed [7:0] qresult;
	requant output_q (
		.value(biased[31:0]),
		.multiplier(qmult),
		.shift(qshift),
		.result(qresult)
	);

	assign bias_overflow = biased > 64'sh7fffffff || biased < -64'sh80000000;
	assign p_read_data = psum[p_read_index];
	assign output_word = obuf[output_index];
	// Quantized convolution results saturate at -127, the pool padding value.
	wire signed [7:0] previous_max = output_word[8 * result_lane +: 8];
	wire signed [7:0] tile_result = pool_accumulate && previous_max > qresult ? previous_max : qresult;

	always @(posedge clk) begin
		if (!rst && p_save)
			psum[p_write_index] <= core_result;
		if (!rst && result_save && !bias_overflow)
			for (integer byte_lane = 0; byte_lane < 4; byte_lane = byte_lane + 1)
				if (result_lane == 2'(byte_lane))
					obuf[output_index][8 * byte_lane +: 8] <= tile_result;
	end
endmodule
