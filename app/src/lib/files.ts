/**
 * Native file dialogs and chapter import.
 *
 * TXT/DOCX/PNG are imported by path (the engine reads the file). JPG/WebP are
 * decoded by the webview (asset protocol + canvas) and sent as PNG, because the
 * engine decodes only PNG itself (no Pillow).
 */
import { convertFileSrc, isTauri } from "@tauri-apps/api/core";
import { open, save } from "@tauri-apps/plugin-dialog";
import { tr } from "../i18n";

export const CHAPTER_EXTENSIONS = ["txt", "docx", "png", "jpg", "jpeg", "webp"];
const CONVERT_TO_PNG = new Set(["jpg", "jpeg", "webp"]);

export const inTauri = (): boolean => isTauri();

export async function pickFile(extensions: string[], name: string): Promise<string | null> {
  if (!inTauri()) return null;
  const picked = await open({ multiple: false, filters: [{ name, extensions }] });
  return typeof picked === "string" ? picked : null;
}

export async function pickFiles(extensions: string[]): Promise<string[]> {
  if (!inTauri()) return [];
  const picked = await open({ multiple: true, filters: [{ name: tr("فصول", "Chapters"), extensions }] });
  return Array.isArray(picked) ? picked : picked ? [picked] : [];
}

export async function pickSavePath(defaultName: string): Promise<string | null> {
  if (!inTauri()) return null;
  return (await save({ defaultPath: defaultName, filters: [{ name: "CSV", extensions: ["csv"] }] })) ?? null;
}

export async function pickFolder(): Promise<string | null> {
  if (!inTauri()) return null;
  return (await open({ directory: true })) ?? null;
}

const EXPORT_FILTERS: Record<string, { name: string; extensions: string[] }> = {
  epub: { name: "EPUB", extensions: ["epub"] },
  docx: { name: "Word", extensions: ["docx"] },
  txt: { name: "Text", extensions: ["txt"] },
  zip: { name: "ZIP", extensions: ["zip"] },
};

/** Native "save as" for an export; null if cancelled or outside the app. */
export async function pickExportPath(defaultName: string, format: string): Promise<string | null> {
  if (!inTauri()) return null;
  return (await save({ defaultPath: defaultName, filters: [EXPORT_FILTERS[format]] })) ?? null;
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

/** Body for POST /projects/{id}/chapters/import: paths, plus JPG/WebP converted
 * to PNG here (the engine decodes PNG only). */
export async function toImportBody(
  paths: string[],
): Promise<{ paths: string[]; images: { name: string; png_base64: string }[] }> {
  const direct: string[] = [];
  const images: { name: string; png_base64: string }[] = [];
  for (const path of paths) {
    if (CONVERT_TO_PNG.has(extension(path))) {
      if (!inTauri()) throw new Error(tr("تحويل JPG/WebP متاح داخل التطبيق فقط؛ استعمل PNG هنا.", "Converting JPG/WebP only works inside the app; use PNG here."));
      images.push({ name: baseName(path), png_base64: await imageToPngBase64(convertFileSrc(path)) });
    } else direct.push(path);
  }
  return { paths: direct, images };
}
