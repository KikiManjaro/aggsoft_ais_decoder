"""Offline tests for continuous NMEA stream decoding.

No network calls: a fake client replaces AISDecoderClient.decode.
"""

import pytest

from aggsoft_ais_decoder import (
    AISDecodeResponse,
    AISShipData,
    InvalidMessageError,
    NMEAStreamDecoder,
    NetworkError,
    StreamStats,
    decode_nmea_stream,
)

SINGLE_1 = "!AIVDM,1,1,,A,13u@ND0P01PJ=0lMH0nN20pl,0*7D"
SINGLE_2 = "!AIVDM,1,1,,A,91>Mn00FjLqGrqPoJ8n0v0p00<wS,0*4B"

MULTI2_P1 = "!AIVDM,2,1,3,A,53nFBv01SJ<thHp1N0a4E:0@0@0@0@0@0@0@0@0,0*31"
MULTI2_P2 = "!AIVDM,2,2,3,A,0@0@0@0@0@0@0@0@0,2*45"

MULTI3_P1 = "!AIVDM,3,1,7,B,53nFBv01SJ<thHp1N0a4E:0@0,0*1A"
MULTI3_P2 = "!AIVDM,3,2,7,B,0@0@0@0@0@0@0@0,0*2B"
MULTI3_P3 = "!AIVDM,3,3,7,B,0@0@0@0@0,2*3C"


def make_response(lines, success=True):
    return AISDecodeResponse(
        success=success,
        raw_message="\n".join(lines),
        decoded=AISShipData(mmsi="123456789") if success else None,
        error=None if success else "no data extracted",
    )


class FakeClient:
    def __init__(self, handler=None):
        self.calls = []
        self.handler = handler
        self.closed = False

    async def decode(self, message):
        lines = [message] if isinstance(message, str) else list(message)
        self.calls.append(lines)
        if self.handler is not None:
            result = self.handler(lines)
            if result is not None:
                return result
        return make_response(lines)

    async def close(self):
        self.closed = True


async def collect(decoder, lines):
    return [response async for response in decoder.decode_stream(lines)]


class TestSingleMessages:
    @pytest.mark.asyncio
    async def test_single_sentence_decoded_and_stats(self):
        client = FakeClient()
        decoder = NMEAStreamDecoder(client)

        responses = await collect(decoder, [SINGLE_1])

        assert len(responses) == 1
        assert responses[0].success is True
        assert responses[0].decoded.mmsi == "123456789"
        assert client.calls == [[SINGLE_1]]
        assert decoder.stats == StreamStats(
            lines_read=1,
            blank_lines=0,
            malformed_lines=0,
            messages_complete=1,
            decoded_ok=1,
            decoded_failed=0,
            multipart_dropped=0,
        )

    @pytest.mark.asyncio
    async def test_multiple_separate_messages(self):
        client = FakeClient()
        decoder = NMEAStreamDecoder(client)

        responses = await collect(decoder, [SINGLE_1, SINGLE_2])

        assert [r.raw_message for r in responses] == [SINGLE_1, SINGLE_2]
        assert client.calls == [[SINGLE_1], [SINGLE_2]]
        assert decoder.stats.messages_complete == 2
        assert decoder.stats.decoded_ok == 2


class TestMultipartAssembly:
    @pytest.mark.asyncio
    async def test_two_fragments_in_order(self):
        client = FakeClient()
        decoder = NMEAStreamDecoder(client)

        responses = await collect(decoder, [MULTI2_P1, MULTI2_P2])

        assert len(responses) == 1
        assert client.calls == [[MULTI2_P1, MULTI2_P2]]
        assert decoder.stats.messages_complete == 1
        assert decoder.stats.decoded_ok == 1
        assert decoder.stats.multipart_dropped == 0
        assert decoder.stats.lines_read == 2

    @pytest.mark.asyncio
    async def test_two_fragments_out_of_order(self):
        client = FakeClient()
        decoder = NMEAStreamDecoder(client)

        responses = await collect(decoder, [MULTI2_P2, MULTI2_P1])

        assert len(responses) == 1
        assert client.calls == [[MULTI2_P1, MULTI2_P2]]
        assert decoder.stats.decoded_ok == 1

    @pytest.mark.asyncio
    async def test_three_fragments_out_of_order(self):
        client = FakeClient()
        decoder = NMEAStreamDecoder(client)

        responses = await collect(
            decoder, [MULTI3_P3, MULTI3_P1, MULTI3_P2]
        )

        assert len(responses) == 1
        assert client.calls == [[MULTI3_P1, MULTI3_P2, MULTI3_P3]]
        assert decoder.stats.messages_complete == 1
        assert decoder.stats.multipart_dropped == 0

    @pytest.mark.asyncio
    async def test_same_sequence_id_different_channels_not_mixed(self):
        a1 = "!AIVDM,2,1,9,A,11111111111111111111,0*11"
        a2 = "!AIVDM,2,2,9,A,22222222222222222222,2*22"
        b1 = "!AIVDM,2,1,9,B,33333333333333333333,0*33"
        b2 = "!AIVDM,2,2,9,B,44444444444444444444,2*44"
        client = FakeClient()
        decoder = NMEAStreamDecoder(client)

        responses = await collect(decoder, [a1, b1, a2, b2])

        assert len(responses) == 2
        assert client.calls == [[a1, a2], [b1, b2]]
        assert decoder.stats.decoded_ok == 2


class TestMalformedAndBlankLines:
    @pytest.mark.asyncio
    async def test_blank_and_malformed_lines_ignored_without_error(self):
        client = FakeClient()
        decoder = NMEAStreamDecoder(client)
        lines = [
            SINGLE_1,
            "",
            "   ",
            "\t",
            "GPGLL,4916.45,N,12311.12,W,225444,A",
            "plain log noise",
            "!AIVDM,notanumber,1,,A,payload,0*00",
            "!AIVDM,2,3,0,A,payload,0*00",
            "!AIVDM,1",
            SINGLE_2,
        ]

        responses = await collect(decoder, lines)

        assert [r.raw_message for r in responses] == [SINGLE_1, SINGLE_2]
        assert client.calls == [[SINGLE_1], [SINGLE_2]]
        assert decoder.stats.lines_read == 10
        assert decoder.stats.blank_lines == 3
        assert decoder.stats.malformed_lines == 5
        assert decoder.stats.messages_complete == 2
        assert decoder.stats.decoded_ok == 2

    @pytest.mark.asyncio
    async def test_incomplete_fragment_dropped_at_end_of_stream(self):
        client = FakeClient()
        decoder = NMEAStreamDecoder(client)

        responses = await collect(decoder, [MULTI2_P1, SINGLE_1])

        assert [r.raw_message for r in responses] == [SINGLE_1]
        assert decoder.stats.messages_complete == 1
        assert decoder.stats.multipart_dropped == 1
        assert decoder.stats.decoded_ok == 1

    @pytest.mark.asyncio
    async def test_incomplete_fragments_dropped_when_buffer_overflows(self):
        client = FakeClient()
        decoder = NMEAStreamDecoder(client, max_pending_lines=4)
        orphan_fragments = [
            f"!AIVDM,2,1,{i},A,1111111111111111111{i},0*00" for i in range(1, 6)
        ]

        responses = await collect(decoder, orphan_fragments + [SINGLE_1])

        assert [r.raw_message for r in responses] == [SINGLE_1]
        assert decoder.stats.lines_read == 6
        assert decoder.stats.messages_complete == 1
        # One orphan dropped on overflow, the four remaining ones at end of stream.
        assert decoder.stats.multipart_dropped == 5
        assert decoder.stats.decoded_ok == 1


class TestInterleaving:
    @pytest.mark.asyncio
    async def test_two_interleaved_messages_with_different_sequence_ids(self):
        x1 = "!AIVDM,2,1,4,A,11111111111111111111,0*11"
        x2 = "!AIVDM,2,2,4,A,22222222222222222222,2*22"
        y1 = "!AIVDM,2,1,5,A,33333333333333333333,0*33"
        y2 = "!AIVDM,2,2,5,A,44444444444444444444,2*44"
        client = FakeClient()
        decoder = NMEAStreamDecoder(client)

        responses = await collect(decoder, [x1, y1, x2, y2])

        assert len(responses) == 2
        assert client.calls == [[x1, x2], [y1, y2]]
        assert decoder.stats.messages_complete == 2
        assert decoder.stats.multipart_dropped == 0
        assert decoder.stats.decoded_ok == 2


class TestErrorHandling:
    @pytest.mark.asyncio
    async def test_network_error_does_not_stop_stream(self):
        def handler(lines):
            if lines == [SINGLE_1]:
                raise NetworkError("connection reset")
            return None

        client = FakeClient(handler=handler)
        decoder = NMEAStreamDecoder(client)

        responses = await collect(decoder, [SINGLE_1, SINGLE_2])

        assert len(responses) == 2
        assert responses[0].success is False
        assert responses[0].raw_message == SINGLE_1
        assert "connection reset" in responses[0].error
        assert responses[1].success is True
        assert decoder.stats.messages_complete == 2
        assert decoder.stats.decoded_ok == 1
        assert decoder.stats.decoded_failed == 1

    @pytest.mark.asyncio
    async def test_invalid_message_error_does_not_stop_stream(self):
        def handler(lines):
            if lines == [SINGLE_1]:
                raise InvalidMessageError("bad sentence")
            return None

        client = FakeClient(handler=handler)
        decoder = NMEAStreamDecoder(client)

        responses = await collect(decoder, [SINGLE_1, SINGLE_2])

        assert len(responses) == 2
        assert responses[0].success is False
        assert "bad sentence" in responses[0].error
        assert responses[1].success is True
        assert decoder.stats.decoded_failed == 1
        assert decoder.stats.decoded_ok == 1

    @pytest.mark.asyncio
    async def test_unsuccessful_response_counted_as_failed(self):
        def handler(lines):
            return make_response(lines, success=False)

        client = FakeClient(handler=handler)
        decoder = NMEAStreamDecoder(client)

        responses = await collect(decoder, [SINGLE_1])

        assert len(responses) == 1
        assert responses[0].success is False
        assert decoder.stats.decoded_failed == 1
        assert decoder.stats.decoded_ok == 0


class TestInputSources:
    @pytest.mark.asyncio
    async def test_async_iterable_with_multiple_lines_and_crlf(self):
        async def source():
            yield MULTI2_P1 + "\r\n"
            yield "   \n"
            yield MULTI2_P2 + "\r\n" + SINGLE_1 + "\n"

        client = FakeClient()
        decoder = NMEAStreamDecoder(client)

        responses = await collect(decoder, source())

        assert [r.raw_message for r in responses] == [
            MULTI2_P1 + "\n" + MULTI2_P2,
            SINGLE_1,
        ]
        assert client.calls == [[MULTI2_P1, MULTI2_P2], [SINGLE_1]]
        assert decoder.stats.lines_read == 4
        assert decoder.stats.blank_lines == 1
        assert decoder.stats.decoded_ok == 2

    @pytest.mark.asyncio
    async def test_chunk_with_crlf_separated_lines(self):
        client = FakeClient()
        decoder = NMEAStreamDecoder(client)
        blob = f"{SINGLE_1}\r\n\r\nnot ais\r\n{SINGLE_2}\r\n"

        responses = await collect(decoder, [blob])

        assert [r.raw_message for r in responses] == [SINGLE_1, SINGLE_2]
        assert decoder.stats.lines_read == 4
        assert decoder.stats.blank_lines == 1
        assert decoder.stats.malformed_lines == 1
        assert decoder.stats.decoded_ok == 2

    @pytest.mark.asyncio
    async def test_delay_waits_between_decode_calls(self, monkeypatch):
        sleeps = []

        async def fake_sleep(seconds):
            sleeps.append(seconds)

        monkeypatch.setattr("aggsoft_ais_decoder.stream.asyncio.sleep", fake_sleep)
        client = FakeClient()
        decoder = NMEAStreamDecoder(client, delay=0.25)

        responses = await collect(decoder, [SINGLE_1, SINGLE_2, SINGLE_1])

        assert len(responses) == 3
        assert sleeps == [0.25, 0.25]


class TestConvenienceFunction:
    @pytest.mark.asyncio
    async def test_decode_nmea_stream_with_provided_client(self):
        client = FakeClient()
        responses = [
            response
            async for response in decode_nmea_stream(
                [SINGLE_1, MULTI2_P1, MULTI2_P2], client=client
            )
        ]

        assert len(responses) == 2
        assert client.calls == [[SINGLE_1], [MULTI2_P1, MULTI2_P2]]
        assert client.closed is False

    @pytest.mark.asyncio
    async def test_decode_nmea_stream_creates_and_closes_client(self, monkeypatch):
        created = []

        class OwnedClient(FakeClient):
            def __init__(self):
                super().__init__()
                created.append(self)

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                await self.close()
                return None

        monkeypatch.setattr(
            "aggsoft_ais_decoder.stream.AISDecoderClient", OwnedClient
        )

        responses = [response async for response in decode_nmea_stream([SINGLE_1])]

        assert len(responses) == 1
        assert len(created) == 1
        assert created[0].closed is True
