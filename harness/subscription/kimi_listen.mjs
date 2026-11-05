// harness/subscription/kimi_listen.mjs
// Purpose: Node preload (``--import``) that makes the Kimi Code CLI's ``kimi web`` serve on the loopback listening socket Haskap made and handed over, instead of binding one itself.
// Used by: harness.subscription.kimi_macos (``with_preload``), on macOS only.
//
// On a Mac the CLI's Seatbelt policy denies every bind (macos_seatbelt.inherited_listener_rules):
// Seatbelt cannot keep a listener on loopback, so Haskap binds 127.0.0.1:PORT itself and
// passes the listening descriptor down. This file only redirects the CLI's first listen on
// that port to the descriptor; it grants nothing. If the CLI listened any other way, the
// kernel refuses the bind and the server does not start.
import net from "node:net";

const fd = Number(process.env.HASKAP_KIMI_LISTEN_FD);
const port = Number(process.env.HASKAP_KIMI_LISTEN_PORT);
delete process.env.HASKAP_KIMI_LISTEN_FD;
delete process.env.HASKAP_KIMI_LISTEN_PORT;

if (Number.isInteger(fd) && fd > 2 && Number.isInteger(port) && port > 0 && port < 65536) {
  const listen = net.Server.prototype.listen;
  let used = false;
  net.Server.prototype.listen = function (...args) {
    const first = args[0];
    const asked = first !== null && typeof first === "object" ? Number(first.port) : Number(first);
    if (!used && asked === port) {
      used = true;
      const done = args.find((a) => typeof a === "function");
      return done ? listen.call(this, { fd }, done) : listen.call(this, { fd });
    }
    return listen.apply(this, args);
  };
}
