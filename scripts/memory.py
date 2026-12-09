from pathlib import Path
import struct


class Image:
	def __init__(self):
		self.next = 0x01010000
		self.parts = []

	def put(self, data, alignment=16, bank="both"):
		data = bytes(data)
		a = (self.next + alignment - 1) & -alignment
		# Store the destination bank in the otherwise unused high address bits.
		tag = {"both": 0, "cpu": 0x80000000, "accel": 0x40000000}[bank]
		self.parts.append((a | tag, data))
		self.next = a + len(data)
		assert self.next < 0x04F00000
		return a

	def words(self, words, bank="both"):
		return self.put(struct.pack("<" + "I" * len(words), *(int(x) & 0xFFFFFFFF for x in words)), bank=bank)

	def write(self, path):
		with Path(path).open("wb") as f:
			f.write(struct.pack("<I", len(self.parts)))
			for a, data in self.parts:
				f.write(struct.pack("<II", a, len(data)))
				f.write(data)
