// 每个线程依次处理分片，只在内存中保留当前片的字节。
const table = Uint32Array.from({ length: 256 }, (_, n) => {
  for (let i = 0; i < 8; i++) n = (n >>> 1) ^ (n & 1 ? 0xedb88320 : 0);
  return n;
});

let pending = Promise.resolve();
self.onmessage = ({ data }: MessageEvent<{ index: number; blob: Blob }>) => {
  pending = pending.then(async () => {
    const { index, blob } = data;
    try {
      const bytes = new Uint8Array(await blob.arrayBuffer());
      let crc = 0xffffffff;
      for (let i = 0; i < bytes.length; i++) crc = (crc >>> 8) ^ table[(crc ^ bytes[i]) & 255];
      self.postMessage({ index, crc: (crc ^ 0xffffffff) >>> 0 });
    } catch {
      self.postMessage({ index, error: "无法读取本地文件，请重新选择" });
    }
  });
};
export {};
