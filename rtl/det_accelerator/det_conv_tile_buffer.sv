`timescale 1ns / 1ps
module det_conv_tile_buffer #(
	parameter ENABLE_BANKED_GATHER = 1
) (
	input wire clk, rst, x_slot, w_slot,
	input wire [31:0] tic, kh, kw, stride_w, stride_h,
	input wire signed [31:0] th, tw, xh, xw, co_count, prefetch_tw, prefetch_xh, prefetch_xw,
	input wire signed [31:0] m0, n0, kpos, kc, kx, ky, lane,
	input wire x_write_valid, w_write_valid,
	input wire signed [31:0] x_write_index, w_write_index,
	input wire [31:0] x_write_data, w_write_data,
	input wire [3:0] x_write_strobe, w_write_strobe,
	input wire prefetch_x_write, prefetch_w_write,
	input wire [12:0] prefetch_write_index,
	input wire [31:0] prefetch_write_data,
	input wire [3:0] prefetch_write_strobe,
	output wire [2:0] channel_shift,
	output wire [31:0] tile_k,
	output reg gather_parallel,
	output reg [31:0] next_a, next_b
);
	// Each W bank holds four output channels, up to 3x3x16 bytes each.
	localparam W_BANK_WORDS = 144;
	localparam W_ADDR_WIDTH = $clog2(W_BANK_WORDS);

	function automatic integer imax (
		input integer a, b
	);

		imax = a > b ? a : b;
	endfunction
	assign channel_shift = tic == 16 ? 3'd4 : (tic == 8 ? 3'd3 : 3'd2);
	wire stride_shift = stride_w == 2;
	// Address a tile in the row-rotated layout when its padded rows fit.
	// Otherwise compact across rows and let gather detect bank conflicts.
	function automatic [10:0] x_location (
		input integer byte_index, width, tile_width, row_pixels,
		input logic swizzled
	);
		integer pixel, packed_pixel, xx, yy;
		reg [1:0] bank;
		reg [8:0] word_address;
		begin
			pixel = byte_index >> channel_shift;
			xx = pixel % imax(width, 1);
			yy = pixel / imax(width, 1);
			if (swizzled) begin
				bank = 2'((xx >> stride_shift) + (yy >> stride_shift) * tile_width);
				packed_pixel = yy * row_pixels +
					((xx >> (2 + stride_shift)) << stride_shift) + (xx & int'(stride_shift));
			end else begin
				bank = 2'(pixel >> stride_shift);
				packed_pixel = ((pixel >> (2 + stride_shift)) << stride_shift) +
					(pixel & int'(stride_shift));
			end
			word_address = 9'((packed_pixel << (channel_shift - 2)) +
					((byte_index & (int'(tic) - 1)) >> 2));
			x_location = {bank, word_address};
		end
	endfunction

	function automatic integer row_pixels(input integer width);
		row_pixels = ((width + (4 << stride_shift) - 1) >> (2 + stride_shift)) << stride_shift;
	endfunction

	wire signed [31:0] current_row = row_pixels(xw), next_row = row_pixels(prefetch_xw);
	wire swizzled_x = 64'(current_row) * 64'(xh) * {32'b0, tic} <= 2048;
	wire swizzled_next_x = 64'(next_row) * 64'(prefetch_xh) * {32'b0, tic} <= 2048;
	wire [10:0] front_x = x_location(x_write_index, xw, tw, current_row, swizzled_x);
	wire [10:0] back_x = x_location(int'({19'b0, prefetch_write_index}), prefetch_xw,
		prefetch_tw, next_row, swizzled_next_x);

	assign tile_k = kh * kw * tic;
	function automatic [1:0] w_bank (
		input integer byte_index
	);
		w_bank = 2'((byte_index / imax(int'(tile_k), 1)) % 4);
	endfunction

	function automatic [W_ADDR_WIDTH-1:0] w_address (
		input integer byte_index
	);
		w_address = W_ADDR_WIDTH'((byte_index / imax(int'(tile_k), 1) / 4) * (int'(tile_k) / 4) +
			(byte_index % imax(int'(tile_k), 1)) / 4);
	endfunction

	reg [35:0] x_read_addr;
	reg [4*W_ADDR_WIDTH-1:0] w_read_addr;
	wire [127:0] x_read_data, w_read_data;
	wire [127:0] x_read_slot0, x_read_slot1, w_read_slot0, w_read_slot1;
	assign x_read_data = x_slot ? x_read_slot1 : x_read_slot0;
	assign w_read_data = w_slot ? w_read_slot1 : w_read_slot0;
	reg [10:0] a_location[0:3];
	integer gather_x, gather_y;

	always @* begin
		gather_parallel = ENABLE_BANKED_GATHER != 0;
		for (integer r = 0; r < 4; r = r + 1) begin
			gather_x = ((m0 + r) % imax(tw, 1)) * int'(stride_w) + kx;
			gather_y = ((m0 + r) / imax(tw, 1)) * int'(stride_h) + ky;
			a_location[r] = x_location((gather_y * xw + gather_x) * int'(tic) + kc,
				xw, tw, current_row, swizzled_x);
		end
		for (integer r = 0; r < 4; r = r + 1)
			for (integer q = 0; q < r; q = q + 1)
				if (m0 + r < th * tw && m0 + q < th * tw && a_location[r][10:9] == a_location[q][10:9])
					gather_parallel = 0;

		x_read_addr = 0;
		w_read_addr = 0;
		for (integer r = 0; r < 4; r = r + 1) begin
			if (m0 + r < th * tw && (gather_parallel || lane == r))
				x_read_addr[a_location[r][10:9] * 9 +: 9] = a_location[r][8:0];
			w_read_addr[r * W_ADDR_WIDTH +: W_ADDR_WIDTH] = W_ADDR_WIDTH'((n0 / 4) * (int'(tile_k) / 4) + kpos / 4);
		end
	end

	always @* begin
		next_a = 0;
		next_b = 0;
		for (integer r = 0; r < 4; r = r + 1) begin
			if (m0 + r < th * tw)
				next_a[r * 8 +: 8] = x_read_data[a_location[r][10:9] * 32 + (kc % 4) * 8 +: 8];
			next_b[r * 8 +: 8] = n0 + r < co_count
				? w_read_data[r * 32 + (kpos % 4) * 8 +: 8] : 8'b0;
		end
	end

	for (genvar slot = 0; slot < 2; slot = slot + 1) begin : slots
		wire x_inactive = x_slot != slot;
		wire w_inactive = w_slot != slot;
		wire [127:0] xr, wr;
		// Keep capacity and ping-pong behavior, but issue one read per tensor per cycle.
		if (ENABLE_BANKED_GATHER == 0) begin : unbanked
			reg [31:0] x_words[0:2047];
			reg [31:0] w_words[0:4*W_BANK_WORDS-1];
			wire [10:0] xa = x_inactive ? back_x : front_x;
			wire signed [31:0] wi = w_inactive ? int'({19'b0, prefetch_write_index}) : w_write_index;
			wire [9:0] wa = 10'(int'(w_bank(wi)) * W_BANK_WORDS + int'(w_address(wi)));
			wire [1:0] xb = a_location[lane[1:0]][10:9];
			wire [10:0] x_read = {xb, x_read_addr[xb * 9 +: 9]};
			wire [9:0] w_read = 10'(int'(lane[1:0]) * W_BANK_WORDS +
				int'(w_read_addr[lane[1:0] * W_ADDR_WIDTH +: W_ADDR_WIDTH]));
			assign xr = {4{x_words[x_read]}};
			assign wr = {4{w_words[w_read]}};
			always @(posedge clk) begin
				for (integer b = 0; b < 4; b = b + 1) begin
					if (!rst && (x_inactive ? prefetch_x_write && prefetch_write_strobe[b] :
							x_write_valid && x_write_strobe[b]))
						x_words[xa][8*b +: 8] <= x_inactive ? prefetch_write_data[8*b +: 8] : x_write_data[8*b +: 8];
					if (!rst && (w_inactive ? prefetch_w_write && prefetch_write_strobe[b] :
							w_write_valid && w_write_strobe[b]))
						w_words[wa][8*b +: 8] <= w_inactive ? prefetch_write_data[8*b +: 8] : w_write_data[8*b +: 8];
				end
			end
		end else begin : banked
			banked_scratch input_store (
				.clk(clk),
				.write_valid(!rst && (x_inactive ? prefetch_x_write : x_write_valid)),
				.write_bank(x_inactive ? back_x[10:9] : front_x[10:9]),
				.write_addr(x_inactive ? back_x[8:0] : front_x[8:0]),
				.write_data(x_inactive ? prefetch_write_data : x_write_data),
				.write_strobe(x_inactive ? prefetch_write_strobe : x_write_strobe),
				.read_addr(x_read_addr),
				.read_data(xr)
			);
			banked_scratch #(.WORDS(W_BANK_WORDS)) weight_store (
				.clk(clk),
				.write_valid(!rst && (w_inactive ? prefetch_w_write : w_write_valid)),
				.write_bank(w_inactive ? w_bank(int'({19'b0, prefetch_write_index})) : w_bank(w_write_index)),
				.write_addr(w_inactive ? w_address(int'({19'b0, prefetch_write_index})) : w_address(w_write_index)),
				.write_data(w_inactive ? prefetch_write_data : w_write_data),
				.write_strobe(w_inactive ? prefetch_write_strobe : w_write_strobe),
				.read_addr(w_read_addr),
				.read_data(wr)
			);
		end
		if (slot == 0) begin : first_slot
			assign x_read_slot0 = xr;
			assign w_read_slot0 = wr;
		end else begin : second_slot
			assign x_read_slot1 = xr;
			assign w_read_slot1 = wr;
		end
	end
endmodule
