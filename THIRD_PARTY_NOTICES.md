# Third-party notices

The repository code itself has no license: all rights reserved (see README). The files below belong to other people and
keep their own licenses.

## Ollama (bundled in the Mac app only, not in this repository)

`REAPER Voice.app` ships the unmodified Ollama macOS arm64 runtime, release v0.40.24
(https://github.com/ollama/ollama/releases/tag/v0.40.24, source: https://github.com/ollama/ollama).
The app starts it as a separate program (`ollama serve`) and talks to it over HTTP on 127.0.0.1.
It also ships the license files of the parts inside that release (llama.cpp / ggml, cpp-httplib, fmt, picojson,
Go dependencies). They are in `REAPER Voice.app/Contents/Resources/ThirdPartyNotices/`.

Ollama license (MIT), from https://github.com/ollama/ollama/blob/v0.40.24/LICENSE:

```
MIT License

Copyright (c) Ollama

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
