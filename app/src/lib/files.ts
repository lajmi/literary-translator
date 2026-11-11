/**
 * Native file dialogs and chapter import.
 *
 * TXT/DOCX/PNG are imported by path (the engine reads the file). JPG/WebP are
 * decoded by the webview (asset protocol + canvas) and uploaded as PNG, because
 * the engine decodes only PNG (standard library, no Pillow).
 */
import { convertFileSrc, isTauri } from "@tauri-apps/api/core";
import { open, save } from "@tauri-apps/plugin-dialog";
import { post } from "../api";

export const CHAPTER_EXTENSIONS = ["txt", "docx", "png", "jpg", "jpeg", "webp"];
const CONVERT_TO_PNG = new Set(["jpg", "jpeg", "webp"]);

export const inTauri = (): boolean => isTauri();

export async function pickFile(extensions: string[], name: string): Promise<string | null> {
  if (!inTauri()) return null;
  const picked = await open({ multiple: false, filters: [{ name, extensions }] });
  return typeof picked === "string" ? picked : null;
}

export async function pickSavePath(defaultName: string): Promise<string | null> {
  if (!inTauri()) return null;
  return (await save({ defaultPath: defaultName, filters: [{ name: "CSV", extensions: ["csv"] }] })) ?? null;
}

const extension = (path: string) => path.split(".").pop()?.toLowerCase() ?? "";
const baseName = (path: string) => path.split(/[\\/]/).pop() ?? path;

async function imageToPngBase64(url: string): Promise<string> {
  const img = new Image();
  img.src = url;
  await img.decode();
  const canvas = document.createElement("canvas");
  canvas.width = img.naturalWidth;
  canvas.height = img.naturalHeight;
  canvas.getContext("2d")!.drawImage(img, 0, 0);
  const blob = await new Promise<Blob>((resolve, reject) =>
    canvas.toBlob((b) => (b ? resolve(b) : reject(new Error("PNG conversion failed"))), "image/png"),
  );
  const bytes = new Uint8Array(await blob.arrayBuffer());
  let binary = "";
  for (let i = 0; i < bytes.length; i += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  }
  return btoa(binary);
}

export interface ImportedChapter {
  id: number;
  project_id: number;
  title: string;
  segment_count: number;
  has_image: boolean;
}

export async function importChapter(projectId: number, path: string): Promise<ImportedChapter> {
  if (CONVERT_TO_PNG.has(extension(path))) {
    if (!inTauri()) throw new Error("تحويل JPG/WebP متاح داخل التطبيق فقط؛ استعمل PNG هنا.");
    const png = await imageToPngBase64(convertFileSrc(path));
    return post<ImportedChapter>("/chapters/import-image", {
      project_id: projectId,
      file_name: baseName(path),
      png_base64: png,
    });
  }
  return post<ImportedChapter>("/chapters/import", { project_id: projectId, path });
}
