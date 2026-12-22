import { API_PATHS } from "../../lib/api";
import { Icon } from "../ui/icon";

export function JasnaDownload({ id, filename, url }: { id?: string; filename: string; url?: string }) {
  const image = /\.(jpg|jpeg|png|webp|bmp|gif|avif|tiff?)$/i.test(filename);
  return (
    <a
      className="js-download js-result-download"
      href={id ? API_PATHS.jasna + "/tasks/" + encodeURIComponent(id) + "/download" : url}
      download
      title={filename.split("/").pop()}
    >
      <Icon name="download" />
      {image ? "下载修复图片" : "下载修复视频"}
    </a>
  );
}
