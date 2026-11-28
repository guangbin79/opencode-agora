/**
 * fetch 形桩服务（Req: F194）——core 测试的 node:http 等价桩：Bun 专属 serve 退役后，
 * 测试与被测核心同享跨运行时纯净（bun/node 双跑均可——bun 实现 node:http）。
 * 入参与原 serve 同形（{ port, fetch }）：fetch 收 web 标准 Request（method/url/
 * headers/json() 同形），回 Response 原样写出；stop()＝原 stop(true) 等价（先断
 * 活套接字再 close，防 keep-alive 挂尾拖延进程退出）。port 只支持 0＝随机口。
 */
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import type { AddressInfo, Socket } from "node:net";

export type StubHandler = (req: Request) => Response | Promise<Response>;

export interface ServeOpts {
  port?: number;
  fetch: StubHandler;
}

export interface StubServer {
  port: number;
  stop(): void;
}

async function toWebRequest(nq: IncomingMessage): Promise<Request> {
  const chunks: Buffer[] = [];
  for await (const c of nq) chunks.push(c as Buffer);
  const body = Buffer.concat(chunks);
  const method = nq.method ?? "GET";
  return new Request(`http://${nq.headers.host ?? "127.0.0.1"}${nq.url}`, {
    method,
    headers: nq.headers as Record<string, string>,
    body: method === "GET" || method === "HEAD" || body.length === 0 ? undefined : body,
  });
}

function writeResponse(nr: ServerResponse, res: Response): void {
  const headers: Record<string, string> = {};
  res.headers.forEach((v, k) => {
    headers[k] = v;
  });
  nr.writeHead(res.status, headers);
  void res.arrayBuffer().then((ab) => {
    nr.end(Buffer.from(ab));
  });
}

export function serveStub(opts: ServeOpts): Promise<StubServer> {
  const srv = createServer((nq, nr) => {
    void toWebRequest(nq)
      .then(opts.fetch)
      .then((res) => writeResponse(nr, res))
      .catch((e: unknown) => {
        nr.writeHead(500);
        nr.end(String(e));
      });
  });
  const sockets = new Set<Socket>();
  srv.on("connection", (s) => {
    sockets.add(s);
    s.on("close", () => sockets.delete(s));
  });
  return new Promise((resolve, reject) => {
    srv.on("error", reject); // listen 失败（fd 耗尽等）终态化 Promise——防永挂零诊断（B 册 R1）
    srv.listen(0, "127.0.0.1", () => {
      resolve({
        port: (srv.address() as AddressInfo).port,
        stop() {
          for (const s of sockets) s.destroy();
          srv.close();
        },
      });
    });
  });
}
