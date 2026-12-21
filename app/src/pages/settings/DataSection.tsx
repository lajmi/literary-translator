import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { get, post, put, type Backup, type DataInfo } from "../../api";
import { useToast } from "../../components/Toast";
import { inTauri, pickExportPath, pickFile, pickFolder } from "../../lib/files";
import { bytes, localDateTime } from "../../lib/format";
import { unsavedEdits } from "../../lib/saveQueue";
import { tr } from "../../i18n";

const kindLabel = (kind: Backup["kind"]): string =>
  ({
    daily: tr("يومية", "Daily"),
    manual: tr("يدوية", "Manual"),
    "before-restore": tr("قبل استعادة", "Before restore"),
    migration: tr("قبل ترقية", "Before upgrade"),
  })[kind];

const unsaved = () =>
  tr(
    "هناك تعديلات لم تُحفظ بعد. افتح المحرر وانتظر حفظها ثم أعد المحاولة.",
    "Some edits are not saved yet. Open the editor, wait for them to save, then try again.",
  );

/** The whole library is about to be replaced: refuse while edits are waiting. */
function guarded<T>(run: () => Promise<T>): Promise<T> {
  return unsavedEdits() ? Promise.reject(new Error(unsaved())) : run();
}

/** Start again on the home page with nothing cached from the old library. */
function reload() {
  window.location.hash = "#/";
  window.location.reload();
}

type Confirm = { label: string; run: () => void } | null;

export default function DataSection() {
  const qc = useQueryClient();
  const toast = useToast();
  const data = useQuery({ queryKey: ["data"], queryFn: () => get<DataInfo>("/data") });
  const [confirm, setConfirm] = useState<Confirm>(null);
  const refresh = () => qc.invalidateQueries({ queryKey: ["data"] });

  const backup = useMutation({
    mutationFn: () => post<Backup>("/backups"),
    onSuccess: () => {
      refresh();
      toast({ message: tr("حُفظت نسخة احتياطية.", "Backup saved.") });
    },
  });
  const restore = useMutation({
    mutationFn: (body: { name?: string; path?: string }) => guarded(() => post("/backups/restore", body)),
    onSuccess: reload,
    onError: () => setConfirm(null),
  });
  const exportAll = useMutation({
    mutationFn: async () => {
      const name = `literary-translator-${new Date().toISOString().slice(0, 10)}.zip`;
      const path = inTauri() ? await pickExportPath(name, "zip") : window.prompt(tr("مسار الملف", "File path"), `/tmp/${name}`);
      return path ? post<{ path: string; size: number }>("/data/export", { path }) : null;
    },
    onSuccess: (r) => r && toast({ message: tr(`صُدِّرت كل البيانات إلى ${r.path} (${bytes(r.size)})`, `All data exported to ${r.path} (${bytes(r.size)})`) }),
  });
  const folder = useMutation({
    mutationFn: (path: string) => guarded(() => put("/data/folder", { path })),
    onSuccess: reload,
    onError: () => setConfirm(null),
  });

  const chooseFile = async () => {
    const path = inTauri() ? await pickFile(["zip", "db"], tr("نسخة احتياطية", "Backup")) : window.prompt(tr("مسار النسخة (.zip أو .db)", "Backup path (.zip or .db)"));
    if (path) setConfirm({ label: tr(`استعادة ${path.split(/[\\/]/).pop()}؟`, `Restore ${path.split(/[\\/]/).pop()}?`), run: () => restore.mutate({ path }) });
  };
  const chooseFolder = async () => {
    const path = inTauri() ? await pickFolder() : window.prompt(tr("المجلد", "Folder"));
    if (path) setConfirm({ label: tr(`استعمال المجلد ${path}؟`, `Use the folder ${path}?`), run: () => folder.mutate(path) });
  };

  const error = [data, backup, restore, exportAll, folder].map((m) => m.error).find(Boolean);
  const busy = restore.isPending || folder.isPending;
  const d = data.data;
  return (
    <>
      <h2>{tr("مجلد البيانات", "Data folder")}</h2>
      <div className="card model-list">
        <div className="model-row">
          <div className="model-main">
            <span><bdi className="ltr">{d?.folder ?? "…"}</bdi></span>
            <span className="muted" style={{ fontSize: 12.5 }}>{tr("المكتبة", "Library")} <bdi className="ltr">{bytes(d?.size)}</bdi></span>
          </div>
          <button className="btn small" onClick={chooseFolder} disabled={busy}>{tr("تغيير المجلد…", "Change folder…")}</button>
        </div>
      </div>
      <p className="muted" style={{ fontSize: 13 }}>
        {tr(
          "عند التغيير تُنسخ مكتبتك إلى المجلد الجديد وتبقى النسخة القديمة مكانها. وإن كانت في المجلد مكتبة فستُفتح هي.",
          "When you change it, your library is copied to the new folder and the old copy stays where it is. If the folder already holds a library, that one is opened.",
        )}
      </p>

      <h2>{tr("النسخ الاحتياطية", "Backups")}</h2>
      <p className="muted" style={{ marginTop: 0 }}>
        {tr(
          `تُحفظ نسخة كل يوم تلقائيًا (آخر ${d?.keep_daily ?? 7})، ونسخة قبل كل ترقية للمكتبة.`,
          `A copy is saved every day automatically (the last ${d?.keep_daily ?? 7}), and one before every library upgrade.`,
        )}
      </p>
      <div className="toolbar" style={{ marginBottom: 12 }}>
        <button className="btn primary" onClick={() => backup.mutate()} disabled={backup.isPending || busy}>{tr("نسخ احتياطي الآن", "Back up now")}</button>
        <button className="btn" onClick={chooseFile} disabled={busy}>{tr("استعادة من ملف…", "Restore from file…")}</button>
        <button className="btn" onClick={() => exportAll.mutate()} disabled={exportAll.isPending}>
          {exportAll.isPending ? tr("يُصدَّر…", "Exporting…") : tr("تصدير كل البيانات…", "Export all data…")}
        </button>
      </div>
      {confirm && (
        <div className="card confirm-card">
          <strong>{confirm.label}</strong>
          <p>{tr("تُحفظ المكتبة الحالية أولًا نسخةً احتياطية، ثم يُعاد تحميل التطبيق.", "The current library is backed up first, then the app reloads.")}</p>
          <div className="toolbar">
            <button className="btn danger" onClick={confirm.run} disabled={busy}>{busy ? "…" : tr("نعم", "Yes")}</button>
            <button className="btn" onClick={() => setConfirm(null)} disabled={busy}>{tr("إلغاء", "Cancel")}</button>
          </div>
        </div>
      )}
      {error && <div className="error-box">{error.message}</div>}
      <div className="card" style={{ overflow: "hidden" }}>
        <table className="data">
          <tbody>
            {d?.backups.map((b) => (
              <tr key={b.name}>
                <td>{localDateTime(b.created_at)}</td>
                <td><span className="pill">{kindLabel(b.kind)}</span></td>
                <td><bdi className="ltr muted">{bytes(b.size)}</bdi></td>
                <td style={{ textAlign: "end" }}>
                  <button
                    className="btn small"
                    disabled={busy}
                    onClick={() => setConfirm({ label: tr(`استعادة نسخة ${localDateTime(b.created_at)}؟`, `Restore the backup of ${localDateTime(b.created_at)}?`), run: () => restore.mutate({ name: b.name }) })}
                  >
                    {tr("استعادة", "Restore")}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {d && !d.backups.length && <div className="empty">{tr("لا نسخ بعد.", "No backups yet.")}</div>}
      </div>
      <p className="muted" style={{ fontSize: 13 }}>
        {tr(
          "للانتقال إلى حاسوب آخر: «تصدير كل البيانات» هنا، ثم «استعادة من ملف» هناك. يحوي الملف المكتبة وصور الصفحات وذاكرة كل رواية بصيغة CSV.",
          "To move to another computer: “Export all data” here, then “Restore from file” there. The file holds the library, the page images and each novel’s memory as CSV.",
        )}
      </p>
    </>
  );
}
