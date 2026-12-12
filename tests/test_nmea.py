from helpers import sentence

from asterpipe import nmea

# The textbook GGA example, with its well-known checksum.
GGA = b"$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47"
RMC = b"$GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W*6A"


def test_checksum_of_the_textbook_sentence():
    body = GGA[1 : GGA.index(b"*")]
    assert nmea.checksum(body) == 0x47


def test_sentences_with_line_endings_pass_unchanged():
    parsed = nmea.parse(GGA + b"\r\n" + RMC + b"\r\n")
    assert parsed.sentences == [GGA + b"\r\n", RMC + b"\r\n"]
    assert (parsed.bad_checksum, parsed.malformed) == (0, 0)


def test_sentences_without_line_endings_get_them():
    # What gpsd cannot read: two sentences back to back, without CRLF.
    parsed = nmea.parse(GGA + RMC)
    assert parsed.sentences == [GGA + b"\r\n", RMC + b"\r\n"]


def test_a_bare_newline_is_enough_too():
    assert nmea.parse(GGA + b"\n").sentences == [GGA + b"\r\n"]


def test_lowercase_checksum_is_valid():
    lower = GGA[:-2] + b"47".lower()
    assert nmea.parse(lower).sentences == [lower + b"\r\n"]


def test_bad_checksum_is_dropped_and_counted():
    parsed = nmea.parse(GGA[:-2] + b"48" + RMC)
    assert parsed.sentences == [RMC + b"\r\n"]
    assert parsed.bad_checksum == 1


def test_a_line_without_checksum_is_malformed():
    parsed = nmea.parse(b"$GPGGA,123519,4807.038,N\r\n" + RMC)
    assert parsed.sentences == [RMC + b"\r\n"]
    assert parsed.malformed == 1


def test_garbage_between_sentences_is_counted_once_per_line():
    parsed = nmea.parse(GGA + b"\r\njunk\r\nmore\r\n" + RMC)
    assert len(parsed.sentences) == 2
    assert parsed.malformed == 2


def test_encapsulated_sentences_start_with_a_bang():
    ais = sentence("AIVDM,1,1,,A,13aEOK?P00PD2wVMdLDRhgvL289?,0,0", crlf=False)
    assert nmea.parse(ais).sentences == [ais + b"\r\n"]


def test_a_datagram_does_not_carry_its_tail_over():
    parsed = nmea.parse(GGA + b"\r\n$GPRMC,123519,A,48")
    assert parsed.sentences == [GGA + b"\r\n"]
    assert parsed.malformed == 1


def test_stream_byte_by_byte_gives_the_same_sentences():
    framer = nmea.StreamFramer()
    found = []
    for byte in GGA + RMC + GGA:  # no CRLF: each sentence ends where its checksum does
        found += framer.feed(bytes([byte])).sentences
    assert found == [GGA + b"\r\n", RMC + b"\r\n", GGA + b"\r\n"]


def test_stream_keeps_a_sentence_cut_before_its_checksum():
    framer = nmea.StreamFramer()
    assert framer.feed(GGA[:-1]).sentences == []
    assert framer.feed(GGA[-1:] + b"\r\n").sentences == [GGA + b"\r\n"]


def test_stream_drops_a_start_that_never_ends():
    framer = nmea.StreamFramer()
    parsed = framer.feed(b"$" + b"A" * (nmea.MAX_PENDING + 10))
    assert parsed.sentences == []
    assert parsed.malformed == 1
    assert framer.feed(GGA).sentences == [GGA + b"\r\n"]


def test_stream_reset_forgets_the_pending_piece():
    framer = nmea.StreamFramer()
    framer.feed(GGA[:20])
    framer.reset()
    assert framer.feed(GGA[20:]).sentences == []
