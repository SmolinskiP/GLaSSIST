(() => {
    "use strict";

    const states = new Set([
        "hidden", "listening", "processing", "responding", "connecting", "success", "error", "update",
    ]);
    const speech = new Set(["listening", "responding"]);
    const params = new URLSearchParams(location.hash.slice(1));
    const wallpaper = window.GLaSSISTWallpaper === true;
    const size = Number(params.get("animation_size"));
    const scale = size >= 50 && size <= 150 ? size / 100 : 1;
    let level;

    function fitArtwork(factor) {
        const canvases = Array.from(document.querySelectorAll("canvas"), canvas => ({
            canvas, transform: canvas.style.transform,
        }));

        function fit() {
            for (const { canvas, transform } of canvases) {
                canvas.style.transform = transform;
                const original = getComputedStyle(canvas).transform;
                const base = original === "none" ? "" : `${original} `;
                canvas.style.transform = `${base}scale(${factor * scale})`;
            }
        }

        fit();
        window.addEventListener("resize", () => requestAnimationFrame(fit));
    }

    function connect(receive, currentState, onAccent) {
        const configuredPort = Number(params.get("animation_port"));
        const port = Number.isInteger(configuredPort) && configuredPort >= 1024 && configuredPort <= 65535
            ? configuredPort : 8765;
        let socket;
        let lastAccent = -Infinity;
        let silenceTimer;
        let response = "";

        function resetAudio() {
            clearTimeout(silenceTimer);
            level = 0;
            receive({ type: "audio_data", fft: [] });
        }

        function acceptAudio(packet) {
            if (!speech.has(currentState())) return;
            const bins = Array.isArray(packet.fft) ? packet.fft : [];
            const previous = level ?? 0;
            // A normalized FFT describes frequency mix, while RMS carries the volume.
            level = Number.isFinite(packet.rms)
                ? 1 - Math.exp(-14 * Math.max(0, packet.rms - .004)) : undefined;
            const now = performance.now();
            const rise = (level ?? 0) - previous;
            if (onAccent && rise >= .15 && level >= previous * 1.4 && now - lastAccent >= 140) {
                lastAccent = now;
                onAccent(Math.min(1, .32 + rise));
            }
            receive({
                type: "audio_data",
                fft: level === undefined ? bins : bins.map(bin => bin * Math.sqrt(level)),
            });
            clearTimeout(silenceTimer);
            silenceTimer = setTimeout(resetAudio, 240);
        }

        function acceptState(packet) {
            if (!states.has(packet.state)) return;
            if (packet.state !== currentState()) {
                resetAudio();
                if (packet.state !== "responding" && packet.state !== "processing") response = "";
            }
            receive(packet);
            if (packet.state === "responding" && response) {
                receive({ type: "response_text", text: response });
            }
        }

        function acceptPacket(packet) {
            switch (packet?.type) {
                case "state_change":
                    acceptState(packet);
                    break;
                case "audio_data":
                    acceptAudio(packet);
                    break;
                case "response_text":
                    if (currentState() === "processing" || currentState() === "responding") {
                        response = typeof packet.text === "string" ? packet.text : "";
                        if (currentState() === "responding" && response) receive(packet);
                    }
                    break;
            }
        }

        if (wallpaper) {
            window.addEventListener("message", event => {
                if (event.source === parent && event.data?.source === "hestia-glasssist") {
                    acceptPacket(event.data.packet);
                }
            });
            parent.postMessage({ source: "glasssist-theme", type: "ready" }, "*");
            return;
        }

        function send(type) {
            if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type }));
        }

        function open() {
            socket = new WebSocket(`ws://localhost:${port}`);
            socket.addEventListener("open", () => send("ready"));
            socket.addEventListener("message", event => {
                let packet;
                try {
                    packet = JSON.parse(event.data);
                } catch {
                    return;
                }
                acceptPacket(packet);
            });
            socket.addEventListener("close", () => {
                acceptState({ type: "state_change", state: "hidden" });
                setTimeout(open, 2000);
            });
        }

        document.addEventListener("click", () => {
            if (currentState() === "hidden") send("activate_voice_command");
        });
        setInterval(() => send("ping"), 30000);
        open();
    }

    window.GLaSSISTOverlay = { connect, fitArtwork, scale, get level() { return level; } };
})();
