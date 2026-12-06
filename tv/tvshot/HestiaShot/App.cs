// HestiaShot: one screenshot at a time of the living-room TV, for the Hestia gateway.
//
// Trimmed from TVShot (github.com/getuliobr/samsung-tv-remote, MIT, credit to its author and to
// HyperTizen for the capture entry points). Kept: the plain whole-screen capture. Dropped: the
// debug and experimental endpoints (one of them calls any virtual-table slot a request names), the
// tiled high-resolution mode (it pauses playback), and the CORS header. Added: a key, a size cap,
// and one request at a time. Design: docs/design/tv-screenshot.md.
//
//   GET /ping                     -> "ok tizen=<version> libs=<which capture libraries exist>"
//   GET /screenshot?w=960&h=540   (header X-Hestia-Key) -> raw frame: Y plane, then UV plane;
//       headers X-Width, X-Height, X-Format (0 = 4:2:0 NV12, 1 = 4:2:2, 2 = 4:4:4), X-YSize, X-UVSize
//
// The key is res/key.txt, put in at build time and never committed. Without it every screenshot
// is refused (fail closed).
using System;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using Tizen.Applications;

namespace HestiaShot
{
    public static class Capture
    {
        const string LibT7 = "/usr/lib/libsec-video-capture.so.0";      // Tizen 7 and older
        const string LibT8 = "/usr/lib/libvideo-capture.so.0.1.0";      // Tizen 8 and newer

        [DllImport(LibT7, CallingConvention = CallingConvention.Cdecl, EntryPoint = "secvideo_api_capture_screen")]
        static extern int CaptureT7(int w, int h, IntPtr info);

        [DllImport(LibT8, CallingConvention = CallingConvention.Cdecl, EntryPoint = "getInstance")]
        static extern IntPtr GetInstanceT8();

        [UnmanagedFunctionPointer(CallingConvention.ThisCall)]
        delegate int CaptureT8Fn(IntPtr self, int w, int h, IntPtr info);

        static IntPtr _t8;
        static CaptureT8Fn _t8Capture;

        public static string TizenVersion
        {
            get
            {
                Tizen.System.Information.TryGetValue("http://tizen.org/feature/platform.version", out string v);
                return v ?? "?";
            }
        }

        static int TizenMajor => int.TryParse(TizenVersion.Split('.')[0], out int m) ? m : 0;

        public static string Libs => $"t7={File.Exists(LibT7)} t8={File.Exists(LibT8)}";

        static int Call(int w, int h, IntPtr info)
        {
            if (TizenMajor < 8)
                return CaptureT7(w, h, info);
            if (_t8 == IntPtr.Zero)
            {
                _t8 = GetInstanceT8();
                if (_t8 == IntPtr.Zero) return -1000;
                IntPtr vtable = Marshal.ReadIntPtr(_t8);
                IntPtr fn = Marshal.ReadIntPtr(vtable, 3 * IntPtr.Size);   // slot 3: capture the screen
                _t8Capture = Marshal.GetDelegateForFunctionPointer<CaptureT8Fn>(fn);
            }
            return _t8Capture(_t8, w, h, info);
        }

        /// (result, width, height, format, Y bytes, UV bytes). Result < 0 is the library's error.
        public static (int, int, int, int, byte[], byte[]) Grab(int w, int h)
        {
            int ySize = w * h, uvSize = w * h * 2;      // room for 4:2:0, 4:2:2 and 4:4:4
            int ps = IntPtr.Size;
            IntPtr pY = Marshal.AllocHGlobal(ySize), pUV = Marshal.AllocHGlobal(uvSize);
            IntPtr info = Marshal.AllocHGlobal(1024);   // the native struct may be bigger than known
            try
            {
                for (int i = 0; i < 1024; i += 4) Marshal.WriteInt32(info, i, 0);
                Marshal.WriteInt32(info, 0, ySize);
                Marshal.WriteInt32(info, 4, uvSize);
                Marshal.WriteIntPtr(info, 16, pY);
                Marshal.WriteIntPtr(info, 16 + ps, pUV);
                int res = Call(w, h, info);
                int rw = Marshal.ReadInt32(info, 8), rh = Marshal.ReadInt32(info, 12);
                int fmt = Marshal.ReadInt32(info, 16 + 2 * ps);
                if (res < 0) return (res, rw, rh, fmt, null, null);
                if (rw <= 0 || rw > w) rw = w;
                if (rh <= 0 || rh > h) rh = h;
                if (fmt < 0 || fmt > 2) fmt = 0;
                int ry = rw * rh;
                int ruv = fmt == 1 ? rw * rh : fmt == 2 ? rw * rh * 2 : rw * rh / 2;
                var y = new byte[ry];
                var uv = new byte[ruv];
                Marshal.Copy(pY, y, 0, ry);
                Marshal.Copy(pUV, uv, 0, ruv);
                return (res, rw, rh, fmt, y, uv);
            }
            finally
            {
                Marshal.FreeHGlobal(pY);
                Marshal.FreeHGlobal(pUV);
                Marshal.FreeHGlobal(info);
            }
        }
    }

    public static class Server
    {
        const int Port = 18765;
        const int MaxW = 960, MaxH = 540;
        static byte[] _key;

        public static void Run()
        {
            try
            {
                string path = Path.Combine(Application.Current.DirectoryInfo.Resource, "key.txt");
                string k = File.Exists(path) ? File.ReadAllText(path).Trim() : "";
                _key = k.Length >= 16 ? Encoding.ASCII.GetBytes(k) : null;
            }
            catch (Exception ex)
            {
                Tizen.Log.Error("HestiaShot", "key: " + ex.Message);
            }
            var listener = new TcpListener(IPAddress.Any, Port);
            listener.Start();
            while (true)
            {
                try
                {
                    using (var client = listener.AcceptTcpClient())   // one request at a time, by design
                        Handle(client);
                }
                catch (Exception ex)
                {
                    Tizen.Log.Error("HestiaShot", "request: " + ex.Message);
                    Thread.Sleep(200);
                }
            }
        }

        static bool KeyOk(string given)
        {
            if (_key == null || given == null) return false;
            byte[] g = Encoding.ASCII.GetBytes(given);
            if (g.Length != _key.Length) return false;
            int diff = 0;
            for (int i = 0; i < g.Length; i++) diff |= g[i] ^ _key[i];
            return diff == 0;
        }

        static void Handle(TcpClient client)
        {
            client.ReceiveTimeout = 5000;
            client.SendTimeout = 10000;
            var stream = client.GetStream();
            var reader = new StreamReader(stream, Encoding.ASCII);
            string requestLine = reader.ReadLine() ?? "";
            var headers = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            string line;
            int count = 0;
            while (!string.IsNullOrEmpty(line = reader.ReadLine()) && count++ < 50)
            {
                int colon = line.IndexOf(':');
                if (colon > 0) headers[line.Substring(0, colon).Trim()] = line.Substring(colon + 1).Trim();
            }
            string[] parts = requestLine.Split(' ');
            string target = parts.Length > 1 ? parts[1] : "/";
            string path = target.Split('?')[0];
            var query = Query(target);

            if (path == "/ping")
            {
                Send(stream, 200, $"ok tizen={Capture.TizenVersion} {Capture.Libs} key={(_key != null)}\n");
                return;
            }
            if (path != "/screenshot")
            {
                Send(stream, 404, "not found\n");
                return;
            }
            headers.TryGetValue("X-Hestia-Key", out string given);
            if (!KeyOk(given))
            {
                Send(stream, 401, _key == null ? "no key installed\n" : "wrong or missing key\n");
                return;
            }
            int w = Clamp(Int(query, "w", MaxW), 64, MaxW), h = Clamp(Int(query, "h", MaxH), 36, MaxH);
            w -= w % 2;
            h -= h % 2;
            (int, int, int, int, byte[], byte[]) shot;
            try
            {
                shot = Capture.Grab(w, h);
            }
            catch (Exception ex)    // a missing library or entry point: say which, to a keyed caller
            {
                Send(stream, 500, $"capture threw {ex.GetType().Name}: {ex.Message}\n");
                return;
            }
            var (res, rw, rh, fmt, y, uv) = shot;
            if (res < 0)
            {
                string why = res == -4 ? "protected content on screen" : res == -2 ? "scaler failure" :
                             res == -1000 ? "capture library unavailable" : "capture failed";
                Send(stream, 503, $"error {res}: {why} (w={rw} h={rh} fmt={fmt})\n");
                return;
            }
            var body = new byte[y.Length + uv.Length];
            Buffer.BlockCopy(y, 0, body, 0, y.Length);
            Buffer.BlockCopy(uv, 0, body, y.Length, uv.Length);
            Send(stream, 200, body, "application/octet-stream",
                 $"X-Width: {rw}\r\nX-Height: {rh}\r\nX-Format: {fmt}\r\nX-YSize: {y.Length}\r\nX-UVSize: {uv.Length}\r\nX-Result: {res}\r\n");
        }

        static void Send(Stream s, int code, string text) =>
            Send(s, code, Encoding.UTF8.GetBytes(text), "text/plain; charset=utf-8", "");

        static void Send(Stream s, int code, byte[] body, string type, string extra)
        {
            string head = $"HTTP/1.1 {code} {(code == 200 ? "OK" : "Error")}\r\nContent-Type: {type}\r\n" +
                          $"Content-Length: {body.Length}\r\nConnection: close\r\n{extra}\r\n";
            var hb = Encoding.ASCII.GetBytes(head);
            s.Write(hb, 0, hb.Length);
            s.Write(body, 0, body.Length);
            s.Flush();
        }

        static Dictionary<string, string> Query(string target)
        {
            var d = new Dictionary<string, string>();
            int q = target.IndexOf('?');
            if (q < 0) return d;
            foreach (var kv in target.Substring(q + 1).Split('&'))
            {
                var p = kv.Split('=');
                if (p.Length == 2) d[p[0]] = Uri.UnescapeDataString(p[1]);
            }
            return d;
        }

        static int Int(Dictionary<string, string> q, string k, int def) =>
            q.TryGetValue(k, out var v) && int.TryParse(v, out int n) ? n : def;

        static int Clamp(int v, int lo, int hi) => Math.Max(lo, Math.Min(hi, v));
    }

    class App : ServiceApplication
    {
        protected override void OnCreate()
        {
            base.OnCreate();
            new Thread(Server.Run) { IsBackground = true, Name = "hestiashot-http" }.Start();
        }

        static void Main(string[] args) => new App().Run(args);
    }
}
