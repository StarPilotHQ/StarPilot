"""Single-track MP4 for the 20 Hz, no-B-frame Annex B stream from Live View."""
import re
from struct import pack

START = re.compile(b'\x00\x00\x00?\x01')
# Safari downloads a whole chunk before it plays any of it, so keep chunks to half a second.
CHUNK_FRAMES = 10
MATRIX = pack('>9I', 65536, 0, 0, 0, 65536, 0, 0, 0, 1 << 30)


def integers(*values):
  return pack(f'>{len(values)}I', *values)


def box(kind, *parts):
  return integers(8 + sum(map(len, parts))) + kind + b''.join(parts)


def metadata(width, height, sps, pps, sizes, sync, offset):
  count = len(sizes)
  offsets = [offset + sum(sizes[:start]) for start in range(0, count, CHUNK_FRAMES)]
  chunks = [(1, min(count, CHUNK_FRAMES), 1)]
  if count > CHUNK_FRAMES and count % CHUNK_FRAMES:
    chunks.append((len(offsets), count % CHUNK_FRAMES, 1))
  timing = integers(0, 0, 0, 20, count)
  movie = box(b'mvhd', timing, integers(65536, 1 << 24), bytes(8), MATRIX, bytes(24), integers(2))
  track = box(b'tkhd', integers(7, 0, 0, 1, 0, count), bytes(16), MATRIX, integers(width << 16, height << 16))
  header = box(b'mdhd', timing, integers(0x55c40000))  # und
  handler = box(b'hdlr', bytes(8), b'vide', bytes(12), b'Video\x00')
  config = box(b'avcC', b'\x01', sps[1:4], b'\xff\xe1', pack('>H', len(sps)), sps, b'\x01', pack('>H', len(pps)), pps)
  entry = box(b'avc1', integers(0, 1), bytes(16), pack('>HH', width, height), integers(72 << 16, 72 << 16, 0),
              pack('>H', 1), bytes(32), pack('>HH', 24, 65535), config)
  tables = box(b'stbl', box(b'stsd', integers(0, 1), entry), box(b'stts', integers(0, 1, count, 1)),
               box(b'stsc', integers(0, len(chunks), *(value for chunk in chunks for value in chunk))), box(b'stsz', integers(0, 0, count, *sizes)),
               box(b'stco', integers(0, len(offsets), *offsets)), box(b'stss', integers(0, len(sync), *sync)))
  refs = box(b'dinf', box(b'dref', integers(0, 1), box(b'url ', integers(1))))
  info = box(b'minf', box(b'vmhd', integers(1, 0, 0)), refs, tables)
  return box(b'moov', movie, box(b'trak', track, box(b'mdia', header, handler, info)))


def write_mp4(output, packets, width, height):
  if not 0 < width <= 4096 or not 0 < height <= 4096 or not 0 < len(packets) <= 1200:
    raise ValueError("Invalid video dimensions or length")
  sizes, sync, parts = [], [], []
  parameters = {}
  for index, packet in enumerate(packets, 1):
    size = 0
    picture = False
    key = False
    for nal in START.split(packet):
      if not nal:
        continue
      kind = nal[0] & 31
      if kind in (7, 8):
        if not 1 <= len(nal) <= 65535 or parameters.setdefault(kind, nal) != nal:
          raise ValueError("Video configuration changed")
        continue
      if kind not in (1, 5, 6):
        continue
      picture |= kind in (1, 5)
      key |= kind == 5
      size += 4 + len(nal)
      parts.extend((integers(len(nal)), nal))
    if not picture or (index == 1 and not key):
      raise ValueError("Missing video frame or initial keyframe")
    if key:
      sync.append(index)
    sizes.append(size)
  if len(parameters.get(7, b'')) < 4 or 8 not in parameters:
    raise ValueError("Missing AVC parameters")
  filetype = box(b'ftyp', b'isom', integers(512), b'isomiso2avc1mp41')
  args = width, height, parameters[7], parameters[8], sizes, sync
  offset = len(filetype) + len(metadata(*args, 0)) + 8
  output.write(filetype)
  output.write(metadata(*args, offset))
  output.write(integers(8 + sum(sizes)) + b'mdat')
  output.writelines(parts)
