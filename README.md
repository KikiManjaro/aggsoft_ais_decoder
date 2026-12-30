# aggsoft-ais-decoder

[![PyPI version](https://img.shields.io/pypi/v/aggsoft-ais-decoder)](https://pypi.org/project/aggsoft-ais-decoder/)
[![Python versions](https://img.shields.io/pypi/pyversions/aggsoft-ais-decoder)](https://pypi.org/project/aggsoft-ais-decoder/)
[![License](https://img.shields.io/pypi/l/aggsoft-ais-decoder)](https://github.com/KikiManjaro/aggsoft_ais_decoder/blob/main/LICENSE)

**Unofficial** Python wrapper for decoding AIS (Automatic Identification System) messages via [aggsoft.com](https://www.aggsoft.com/).

> **Note**: This library is not affiliated with, endorsed by, or connected to aggsoft.com. The service is provided by a third party.

## Features

- Decode AIS messages types 1-27
- Support for single and multipart NMEA sentences
- Async/await API with httpx
- Streaming decoder for continuous NMEA feeds (async generator)
- Configurable HTML fallback parser
- Comprehensive error handling

## Requirements

> **Internet connection required** - This library relies on the aggsoft.com online service to decode AIS messages. The messages are sent to a third-party server for processing.

## User Responsibility

- **Do not spam the service** with excessive requests. Use appropriate delays between requests (see `decode_batch` delay parameter).
- **Verify compliance** with aggsoft.com's terms of service before using this library.
- **You are responsible** for ensuring your usage of the service is appropriate.

## Installation

```bash
pip install aggsoft-ais-decoder
```

Or install from source:

```bash
pip install -e .
```

## Quick Start

```python
from aggsoft_ais_decoder import AISDecoderClient, decode

async def main():
    # Using client
    async with AISDecoderClient() as client:
        result = await client.decode("!AIVDM,1,1,,A,13u@ND0P01PJ=0lMH0nN20pl,0*7D")
        if result.success:
            print(f"Ship: {result.decoded.ship_name}")
            print(f"Position: {result.decoded.position}")

    # Or module-level function
    result = await decode("!AIVDM,1,1,,A,13u@ND0P01PJ=0lMH0nN20pl,0*7D")
```

## Configuration

```python
from aggsoft_ais_decoder import AISDecoderClient

# Enable HTML fallback if JSON parsing fails (default: False)
client = AISDecoderClient(enable_html_fallback=True)

# Customize timeout (default: 30 seconds)
client = AISDecoderClient(timeout=60.0)
```

## API Reference

### AISDecoderClient

```python
client = AISDecoderClient(
    enable_html_fallback=False,  # Use HTML parser if JSON fails
    timeout=30.0                  # Request timeout in seconds
)
```

**Methods:**
- `decode(message: str | list[str])` - Decode single or multipart message
- `decode_batch(messages: list[str], delay=0.5)` - Decode multiple messages

**Returns:** `AISDecodeResponse` with:
- `success: bool`
- `decoded: AISShipData | None`
- `error: str | None`

### Module Functions

```python
from aggsoft_ais_decoder import decode, decode_batch

# Single message
result = await decode("!AIVDM,1,1,,A,13u@ND0P01PJ=0lMH0nN20pl,0*7D")

# Multipart message (list)
result = await decode(["!AIVDM,2,1,,A,13u@ND0P01Pj00000000000000", "!AIVDM,2,2,,A,0000000000000000000000000"])

# Batch
results = await decode_batch(["!AIVDM,1,1,,A,13u@ND0P01PJ=0lMH0nN20pl,0*7D"])
```

## Streaming Decoding

For a continuous feed (log file, TCP socket, serial receiver), use `NMEAStreamDecoder`. It reads lines one at a time, ignores blank and malformed lines, reassembles multipart sentences and keeps counters in `stats`.

```python
import asyncio
from aggsoft_ais_decoder import AISDecoderClient, NMEAStreamDecoder

async def main():
    async with AISDecoderClient() as client:
        decoder = NMEAStreamDecoder(client, max_pending_lines=64, delay=1.0)

        with open("ais.log", "r", encoding="utf-8") as log_file:
            async for result in decoder.decode_stream(log_file):
                if result.success:
                    print(result.decoded.mmsi, result.decoded.position)
                else:
                    print("decode failed:", result.error)

        print(decoder.stats)

asyncio.run(main())
```

Reading from an asyncio TCP stream:

```python
import asyncio
from aggsoft_ais_decoder import AISDecoderClient, NMEAStreamDecoder

async def main(host="127.0.0.1", port=10110):
    reader, writer = await asyncio.open_connection(host, port)
    try:
        async def incoming_lines():
            while True:
                data = await reader.readuntil(b"\n")
                yield data.decode("ascii", errors="replace")

        async with AISDecoderClient() as client:
            decoder = NMEAStreamDecoder(client, delay=1.0)
            async for result in decoder.decode_stream(incoming_lines()):
                print(result.raw_message, result.success)
            print(decoder.stats)
    finally:
        writer.close()
        await writer.wait_closed()

asyncio.run(main())
```

One-line helper (creates and closes its own client):

```python
from aggsoft_ais_decoder import decode_nmea_stream

async def main():
    async for result in decode_nmea_stream(["!AIVDM,1,1,,A,13u@ND0P01PJ=0lMH0nN20pl,0*7D"]):
        print(result.success, result.decoded)
```

Behavior:
- Blank or whitespace-only lines increment `stats.blank_lines` and are skipped.
- Lines without a valid `!AIVDM`/`!AIVDO`/`$AIVDM`/`$AIVDO` prefix, or with an unreadable fragment header, increment `stats.malformed_lines` and are skipped. The stream never stops on a bad line.
- Multipart sentences (`total > 1`) are grouped by `(prefix, sequence id, channel)` and sent to `client.decode` as a list ordered by fragment number.
- Incomplete multipart groups are dropped and counted in `stats.multipart_dropped` when the stream ends or when pending fragments exceed `max_pending_lines`.
- A `NetworkError`, `InvalidMessageError` or other `AISDecodeError` raised while decoding is converted into an `AISDecodeResponse(success=False)` and yielded; the stream continues. `stats.decoded_failed` counts it.
- When `delay > 0`, the decoder sleeps that many seconds between two decode calls.

`StreamStats` fields: `lines_read`, `blank_lines`, `malformed_lines`, `messages_complete`, `decoded_ok`, `decoded_failed`, `multipart_dropped`.

## Dependencies

- httpx >= 0.27.0
- pydantic >= 2.0.0
- beautifulsoup4 >= 4.12.0

## Development

```bash
# Install dev dependencies
pip install -r requirements-dev.txt

# Run tests
pytest tests/
```

## Links

- [PyPI Package](https://pypi.org/project/aggsoft-ais-decoder/)
- [GitHub Repository](https://github.com/KikiManjaro/aggsoft_ais_decoder)
- [Issue Tracker](https://github.com/KikiManjaro/aggsoft_ais_decoder/issues)

## Legal

**Copyright (c) 2026 KikiManjaro**

This library is provided under the MIT License.

aggsoft.com is a third-party service. All rights reserved by their respective owners.