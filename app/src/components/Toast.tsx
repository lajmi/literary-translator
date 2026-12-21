import { createContext, useCallback, useContext, useRef, useState } from "react";
import { tr } from "../i18n";

/** A short message at the bottom of the window, optionally with an action ("تراجع"). */
export interface ToastOptions {
  message: string;
  action?: { label: string; run: () => void };
  ms?: number;
}

const ToastContext = createContext<(t: ToastOptions) => void>(() => {});

export const useToast = () => useContext(ToastContext);

export function ToastProvider({ children }: { children: React.ReactNode }) {
  const [toast, setToast] = useState<ToastOptions | null>(null);
  const timer = useRef<number | undefined>(undefined);
  const show = useCallback((t: ToastOptions) => {
    window.clearTimeout(timer.current);
    setToast(t);
    timer.current = window.setTimeout(() => setToast(null), t.ms ?? 8000);
  }, []);
  return (
    <ToastContext.Provider value={show}>
      {children}
      {toast && (
        <div className="toast" role="status">
          <span>{toast.message}</span>
          {toast.action && (
            <button
              className="toast-action"
              onClick={() => {
                toast.action!.run();
                setToast(null);
              }}
            >
              {toast.action.label}
            </button>
          )}
          <button className="toast-close" aria-label={tr("إغلاق", "Close")} onClick={() => setToast(null)}>
            ×
          </button>
        </div>
      )}
    </ToastContext.Provider>
  );
}
