# Load test: results

**Measured on one PC, with the mock instead of real AI models. This says nothing about the speed of
the public server on Render, or of Gemini and Groq.** [METHOD.md](METHOD.md) was committed before
measuring. Every request is in [`results/`](results), one line each, and
`python loadtest/summarize.py` makes this page from them.

**Computer:** a laptop with an Intel Core i7-12650HX (14 cores, 20 threads) and 16 GB of memory. Windows 11 with
Docker Desktop 29.10.2, whose virtual machine had all 20 threads and 7.6 GB. The gateway ran as one process, as it
will on Render. The desktop's usual programs were open. Measured on 26 December 2026.

## Overhead

In milliseconds, at 20 requests a second. The mock answers at once, so all of this is the gateway,
plus HTTP and the network inside Docker. `/livez` does nothing, which shows how much those two take.

|  | Run 1 | Run 2 | Run 3 | Median |
| --- | --- | --- | --- | --- |
| `/livez`, p50 | 3.4 | 3.9 | 4.6 | **3.9** |
| `/livez`, p95 | 6.3 | 6.8 | 6.7 | **6.7** |
| Chat, p50 | 10.8 | 11.8 | 16.5 | **11.8** |
| Chat, p95 | 19.5 | 18.4 | 21.4 | **19.5** |
| Chat with a budget, p50 | 17.6 | 18.6 | 25.4 | **18.6** |
| Chat with a budget, p95 | 28.5 | 27.4 | 31.2 | **28.5** |

Five clients ask at the same moment and then pause, so most requests wait for another one. One client
alone gets its answers sooner, as the first line for each run below shows.

## Requests a second

The most in one step without an error and with p95 at most 250 ms, for one gateway process.

|  | Run 1 | Run 2 | Run 3 | Median |
| --- | --- | --- | --- | --- |
| Chat | 386 | 366 | 266 | **366** |
| Chat with a budget | 220 | 252 | 240 | **240** |

**The runs differ a lot,** and one was much slower from the start. The desktop's other programs share
the processor, so read these as "a few hundred", not as exact numbers.

Every step, chat:

| Run | At once | Requests a second | p50 ms | p95 ms | Errors |
| --- | --- | --- | --- | --- | --- |
| 1 | 1 | 224 | 4.2 | 5.8 | 0 |
| 1 | 2 | 287 | 6.8 | 8.4 | 0 |
| 1 | 4 | 334 | 11.9 | 14.0 | 0 |
| 1 | 8 | 278 | 27.4 | 41.0 | 0 |
| 1 | 16 | 357 | 43.8 | 57.2 | 0 |
| 1 | 32 | 386 | 81.2 | 107.2 | 0 |
| 1 | 64 | 362 | 177.6 | 212.1 | 0 |
| 1 | 128 | 330 | 385.1 | 444.5 | 0 |
| 2 | 1 | 202 | 4.8 | 6.2 | 0 |
| 2 | 2 | 260 | 7.5 | 9.6 | 0 |
| 2 | 4 | 327 | 11.9 | 15.7 | 0 |
| 2 | 8 | 310 | 25.1 | 32.4 | 0 |
| 2 | 16 | 336 | 45.4 | 65.2 | 0 |
| 2 | 32 | 366 | 85.8 | 112.5 | 0 |
| 2 | 64 | 356 | 179.2 | 238.5 | 0 |
| 2 | 128 | 328 | 382.0 | 454.5 | 0 |
| 3 | 1 | 111 | 8.8 | 10.6 | 0 |
| 3 | 2 | 149 | 13.2 | 15.6 | 0 |
| 3 | 4 | 262 | 12.5 | 23.2 | 0 |
| 3 | 8 | 266 | 28.9 | 40.6 | 0 |
| 3 | 16 | 189 | 82.6 | 103.8 | 0 |
| 3 | 32 | 198 | 157.7 | 203.2 | 0 |
| 3 | 64 | 274 | 202.7 | 356.3 | 0 |

Every step, chat with a budget:

| Run | At once | Requests a second | p50 ms | p95 ms | Errors |
| --- | --- | --- | --- | --- | --- |
| 1 | 1 | 115 | 8.4 | 11.3 | 0 |
| 1 | 2 | 162 | 12.0 | 15.3 | 0 |
| 1 | 4 | 202 | 19.2 | 25.1 | 0 |
| 1 | 8 | 220 | 35.5 | 46.7 | 0 |
| 1 | 16 | 198 | 80.3 | 112.2 | 0 |
| 1 | 32 | 189 | 160.2 | 251.4 | 0 |
| 2 | 1 | 94 | 10.3 | 14.0 | 0 |
| 2 | 2 | 100 | 19.6 | 24.7 | 0 |
| 2 | 4 | 117 | 35.1 | 45.6 | 0 |
| 2 | 8 | 199 | 38.7 | 54.7 | 0 |
| 2 | 16 | 185 | 78.3 | 139.3 | 0 |
| 2 | 32 | 252 | 123.4 | 190.2 | 0 |
| 2 | 64 | 199 | 292.3 | 572.0 | 0 |
| 3 | 1 | 65 | 15.0 | 18.9 | 0 |
| 3 | 2 | 89 | 21.8 | 26.9 | 0 |
| 3 | 4 | 117 | 33.7 | 38.9 | 0 |
| 3 | 8 | 204 | 38.8 | 48.8 | 0 |
| 3 | 16 | 122 | 126.1 | 168.8 | 0 |
| 3 | 32 | 240 | 119.9 | 234.4 | 0 |
| 3 | 64 | 275 | 217.7 | 424.6 | 0 |

**Was the tool the limit?** No. Locust needed at most 14% of one processor in
these steps, and got 1,769 answers a second from `/livez`.

## Cache

The same 2,000 questions with and without the cache, at the mock's made-up price.
**30% are repeats because the test was written that way,** so the saving is not a discovery. It shows
whether the cache finds the repeats, and whether the bill goes down by as much.

|  | Run 1 | Run 2 | Run 3 | Median |
| --- | --- | --- | --- | --- |
| Answered from the cache, % | 30.0 | 30.0 | 30.0 | **30.0** |
| Cost without the cache, made-up $ | 10.2 | 10.2 | 10.2 | **10.2** |
| Cost with the cache, made-up $ | 7.1 | 7.1 | 7.1 | **7.1** |
| Saved, % | 30.0 | 30.0 | 30.0 | **30.0** |
| From the cache, p50 ms | 26.4 | 34.4 | 26.9 | **26.9** |
| Not from the cache, p50 ms | 49.7 | 65.5 | 50.6 | **50.6** |

## Fallback

The first model refuses every request with "too busy, try again in 1 second" (a 429).
735 requests in all with a fallback, and
735 without one.

|  | Run 1 | Run 2 | Run 3 | Median |
| --- | --- | --- | --- | --- |
| With a fallback, answered, % | 100.0 | 100.0 | 100.0 | **100.0** |
| Without one, answered, % | 0.0 | 0.0 | 0.0 | **0.0** |
| With a fallback, p50 ms | 1015.1 | 1013.5 | 1011.9 | **1013.5** |
| With a fallback, p95 ms | 1031.8 | 1031.6 | 1021.1 | **1031.6** |
| With a fallback, slowest ms | 1048.0 | 1054.1 | 1040.5 | **1048.0** |

**Every fallback took about a second.** The gateway waits the second that the busy model asks for,
tries it once more, and only then switches. It never leaves a busy model alone, because busy is not
broken. A model with server errors is left alone after 5 failures, but this test did not measure that.
Because each answer took a second, there were about 10 requests a second instead of the planned 20.
