import { useEffect, useRef, useState } from "react";
import jsQR from "jsqr";

type Props = {
  /** Called once per scanned code; the same code is ignored for a few seconds. */
  onCode: (code: string) => void;
  paused?: boolean;
};

const SCAN_EVERY_MS = 200;
const REPEAT_AFTER_MS = 3000;

/** Reads ticket QR codes with the device camera (rear camera on phones). */
export default function TicketScanner({ onCode, paused = false }: Props) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const onCodeRef = useRef(onCode);
  const pausedRef = useRef(paused);
  const [active, setActive] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    onCodeRef.current = onCode;
    pausedRef.current = paused;
  });

  useEffect(() => {
    if (!active) return;
    let stream: MediaStream | null = null;
    let timer = 0;
    let stopped = false;
    let last = { code: "", at: 0 };

    async function start() {
      if (!navigator.mediaDevices?.getUserMedia) {
        setError("This browser cannot open the camera. Type the ticket code below instead.");
        setActive(false);
        return;
      }
      try {
        stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" }, audio: false });
      } catch {
        setError("Camera access was blocked. Allow the camera for this site, or type the ticket code below.");
        setActive(false);
        return;
      }
      if (stopped || !videoRef.current) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      videoRef.current.srcObject = stream;
      await videoRef.current.play().catch(() => undefined);
      timer = window.setInterval(scanFrame, SCAN_EVERY_MS);
    }

    function scanFrame() {
      const video = videoRef.current;
      const canvas = canvasRef.current;
      if (pausedRef.current || !video || !canvas || video.readyState < video.HAVE_ENOUGH_DATA) return;
      // Scale down large frames: faster to decode and still plenty for a QR code.
      const scale = Math.min(1, 640 / Math.max(video.videoWidth, video.videoHeight));
      canvas.width = Math.round(video.videoWidth * scale);
      canvas.height = Math.round(video.videoHeight * scale);
      const context = canvas.getContext("2d", { willReadFrequently: true });
      if (!context) return;
      context.drawImage(video, 0, 0, canvas.width, canvas.height);
      const image = context.getImageData(0, 0, canvas.width, canvas.height);
      const found = jsQR(image.data, image.width, image.height, { inversionAttempts: "dontInvert" });
      if (!found?.data) return;
      const now = Date.now();
      if (found.data === last.code && now - last.at < REPEAT_AFTER_MS) return;
      last = { code: found.data, at: now };
      onCodeRef.current(found.data);
    }

    void start();
    return () => {
      stopped = true;
      window.clearInterval(timer);
      stream?.getTracks().forEach((track) => track.stop());
    };
  }, [active]);

  return (
    <div className="scanner">
      {active ? (
        <>
          <video ref={videoRef} className="scanner-video" muted playsInline aria-label="Camera preview" />
          <canvas ref={canvasRef} hidden />
          <button type="button" className="purchase-back" onClick={() => setActive(false)}>Stop camera</button>
        </>
      ) : (
        <button type="button" className="scanner-start" onClick={() => {
          setError("");
          setActive(true);
        }}>
          📷 Start scanning with the camera
        </button>
      )}
      {error && <p className="notice notice-error" role="alert">{error}</p>}
    </div>
  );
}
