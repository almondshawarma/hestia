// HestiaShot: one screenshot at a time of the living-room TV, for the Hestia gateway.
//
// Built on what two MIT projects found: TVShot (github.com/getuliobr/samsung-tv-remote) and
// TizenAmbilight (github.com/RitwickVerma/TizenAmbilight), which recovered the entry points and
// struct layouts below and proved them on 2025 Samsung sets (Tizen 9 and 10). Credit to both, and
// to HyperTizen. Capture needs the package signed with a Samsung PARTNER-privilege distributor
// certificate: with Public, the capture libraries can't load libtzcapturec.so (EPERM).
//
// Deliberately absent: debug endpoints, arbitrary native calls, the tiled high-resolution mode
// (it pauses playback), CORS. Added: a key, a size cap, one request at a time.
// Design: docs/design/tv-screenshot.md.
//
//   GET /ping -> "ok tizen=<version> ..." (no key: says only that it's alive)
//   GET /screenshot?mode=ui|video|screen&w=960&h=540   (header X-Hestia-Key)
//     ui     the app/menu layer (what a keyboard or dialog is drawn on), as a PNG (image/png)
//     video  the playing video plane, raw NV12: Y plane then UV plane (application/octet-stream)
//     screen whole screen if this firmware still exports it, raw NV12
//   Raw frames carry X-Width, X-Height, X-Format (0 = NV12), X-YSize, X-UVSize.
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
    static class Native
    {
        const int RTLD_NOW = 2;
        [DllImport("libdl.so.2")] static extern IntPtr dlopen(string file, int flags);
        [DllImport("libdl.so.2")] static extern IntPtr dlsym(IntPtr handle, string name);
        [DllImport("libdl.so.2")] static extern IntPtr dlerror();

        static string Err()
        {
            IntPtr p = dlerror();
            return p == IntPtr.Zero ? "" : Marshal.PtrToStringAnsi(p);
        }

        /// The function's address, or an error string naming what failed.
        public static IntPtr Resolve(string lib, string symbol, out string error)
        {
            error = null;
            Err();
            IntPtr h = dlopen(lib, RTLD_NOW);
            if (h == IntPtr.Zero) { error = $"dlopen {lib}: {Err()}"; return IntPtr.Zero; }
            IntPtr f = dlsym(h, symbol);
            if (f == IntPtr.Zero) { error = $"dlsym {symbol}: {Err()}"; return IntPtr.Zero; }
            return f;
        }
    }

    public class Frame
    {
        public int Rc;
        public string Error;
        public byte[] Png;                  // mode ui
        public int W, H, Format;            // modes video/screen
        public byte[] Y, UV;
    }

    /// The app/menu layer, via libdisplay-capture-api: dc_request_capture_to_file_sync writes a PNG.
    /// _dc_capt_req_data is 296 bytes (offsets from TizenAmbilight's disassembly, ARM32).
    static class UiCapture
    {
        const string Lib = "/usr/lib/libdisplay-capture-api.so.0.0";
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int Fn(IntPtr req);
        static Fn _fn;

        public static Frame Grab(int w, int h)
        {
            var f = new Frame();
            if (_fn == null)
            {
                IntPtr p = Native.Resolve(Lib, "dc_request_capture_to_file_sync", out f.Error);
                if (p == IntPtr.Zero) { f.Rc = -1000; return f; }
                _fn = Marshal.GetDelegateForFunctionPointer<Fn>(p);
            }
            string dir = Application.Current.DirectoryInfo.Data.TrimEnd('/');
            string name = "shot.png";
            IntPtr req = Marshal.AllocHGlobal(296), d = Marshal.StringToHGlobalAnsi(dir),
                   n = Marshal.StringToHGlobalAnsi(name);
            try
            {
                for (int i = 0; i < 296; i++) Marshal.WriteByte(req, i, 0);
                Marshal.WriteInt32(req, 0x00, 4);       // app_type
                Marshal.WriteInt32(req, 0x04, 0);       // capture_mode (only 0 works)
                Marshal.WriteInt32(req, 0x08, 0);       // compress_type: PNG
                Marshal.WriteInt32(req, 0x0c, 90);      // jpeg_quality: unused for PNG, never 0
                Marshal.WriteIntPtr(req, 0x10, d);      // dir_path
                Marshal.WriteIntPtr(req, 0x14, n);      // file_name
                Marshal.WriteInt32(req, 0x18, w);
                Marshal.WriteInt32(req, 0x1c, h);
                f.Rc = _fn(req);
                f.W = Marshal.ReadInt32(req, 0x20);
                f.H = Marshal.ReadInt32(req, 0x24);
                string ret = Marshal.PtrToStringAnsi(IntPtr.Add(req, 0x28)) ?? "";
                if (f.Rc != 0) { f.Error = $"rc={f.Rc}"; return f; }
                string path = ret.Length > 0 ? ret : Path.Combine(dir, name);
                if (!File.Exists(path)) { f.Rc = -1001; f.Error = $"no file at {path}"; return f; }
                f.Png = File.ReadAllBytes(path);
                File.Delete(path);              // nothing is kept on the TV either
                return f;
            }
            finally
            {
                Marshal.FreeHGlobal(n); Marshal.FreeHGlobal(d); Marshal.FreeHGlobal(req);
            }
        }
    }

    /// The video plane (or the whole screen, if exported), via libvideo-capture: NV12 into our buffers.
    /// secvideo_capture_param: +0x00 y size, +0x04 c size, +0x08 ret w, +0x0c ret h, +0x10 y ptr,
    /// +0x14 c ptr, +0x1c color format, +0x2c y pitch, +0x30 c pitch (TizenAmbilight, ARM32).
    static class PlaneCapture
    {
        const string Lib = "/usr/lib/libvideo-capture.so.0.1.0";
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int Fn(int w, int h, IntPtr param);
        static readonly Dictionary<string, Fn> _fns = new Dictionary<string, Fn>();

        public static Frame Grab(string symbol, int w, int h)
        {
            var f = new Frame();
            if (!_fns.TryGetValue(symbol, out Fn fn))
            {
                IntPtr p = Native.Resolve(Lib, symbol, out f.Error);
                if (p == IntPtr.Zero) { f.Rc = -1000; return f; }
                fn = _fns[symbol] = Marshal.GetDelegateForFunctionPointer<Fn>(p);
            }
            int ySize = w * h, cSize = w * h;   // NV12 needs w*h/2 for C; give it room
            IntPtr pY = Marshal.AllocHGlobal(ySize), pC = Marshal.AllocHGlobal(cSize),
                   prm = Marshal.AllocHGlobal(256);
            try
            {
                for (int i = 0; i < 256; i += 4) Marshal.WriteInt32(prm, i, 0);
                Marshal.WriteInt32(prm, 0x00, ySize);
                Marshal.WriteInt32(prm, 0x04, cSize);
                Marshal.WriteIntPtr(prm, 0x10, pY);
                Marshal.WriteIntPtr(prm, 0x14, pC);
                f.Rc = fn(w, h, prm);
                f.W = Marshal.ReadInt32(prm, 0x08);
                f.H = Marshal.ReadInt32(prm, 0x0c);
                f.Format = Marshal.ReadInt32(prm, 0x1c);
                int yPitch = Marshal.ReadInt32(prm, 0x2c), cPitch = Marshal.ReadInt32(prm, 0x30);
                if (f.Rc != 0) { f.Error = f.Rc == -4 ? "protected content on screen" : $"rc={f.Rc}"; return f; }
                if (f.W <= 0 || f.W > w) f.W = w;
                if (f.H <= 0 || f.H > h) f.H = h;
                if (yPitch < f.W || yPitch > w) yPitch = f.W;
                if (cPitch < f.W || cPitch > w) cPitch = f.W;
                f.Y = Unpitch(pY, f.W, f.H, yPitch);
                f.UV = Unpitch(pC, f.W, f.H / 2, cPitch);
                return f;
            }
            finally
            {
                Marshal.FreeHGlobal(pY); Marshal.FreeHGlobal(pC); Marshal.FreeHGlobal(prm);
            }
        }

        static byte[] Unpitch(IntPtr src, int w, int rows, int pitch)
        {
            var out_ = new byte[w * rows];
            for (int r = 0; r < rows; r++) Marshal.Copy(IntPtr.Add(src, r * pitch), out_, r * w, w);
            return out_;
        }
    }

    public static class Server
    {
        const int Port = 18765;
        const int MaxW = 960, MaxH = 540;
        static byte[] _key;

        static string TizenVersion
        {
            get
            {
                Tizen.System.Information.TryGetValue("http://tizen.org/feature/platform.version", out string v);
                return v ?? "?";
            }
        }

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
                Send(stream, 200, $"ok tizen={TizenVersion} key={(_key != null)}\n");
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
            query.TryGetValue("mode", out string mode);
            mode = mode ?? "ui";
            Frame f;
            try
            {
                if (mode == "ui") f = UiCapture.Grab(w, h);
                else if (mode == "video") f = PlaneCapture.Grab("secvideo_api_capture_video_main", w, h);
                else if (mode == "screen") f = PlaneCapture.Grab("secvideo_api_capture_screen", w, h);
                else { Send(stream, 400, "mode is ui, video or screen\n"); return; }
            }
            catch (Exception ex)
            {
                Send(stream, 500, $"capture threw {ex.GetType().Name}: {ex.Message}\n");
                return;
            }
            if (f.Error != null)
            {
                Send(stream, 503, $"{mode}: {f.Error}\n");
                return;
            }
            if (f.Png != null)
            {
                Send(stream, 200, f.Png, "image/png", $"X-Width: {f.W}\r\nX-Height: {f.H}\r\n");
                return;
            }
            var body = new byte[f.Y.Length + f.UV.Length];
            Buffer.BlockCopy(f.Y, 0, body, 0, f.Y.Length);
            Buffer.BlockCopy(f.UV, 0, body, f.Y.Length, f.UV.Length);
            Send(stream, 200, body, "application/octet-stream",
                 $"X-Width: {f.W}\r\nX-Height: {f.H}\r\nX-Format: {f.Format}\r\nX-YSize: {f.Y.Length}\r\nX-UVSize: {f.UV.Length}\r\n");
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
