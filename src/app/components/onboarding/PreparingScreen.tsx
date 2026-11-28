import { useEffect, useRef } from "react";

interface PreparingScreenProps {
  onComplete: () => void;
  status: string;
}

export function PreparingScreen({onComplete, status}: PreparingScreenProps) {
  const started = useRef(false);
  useEffect(() => {
    if (!started.current) {
      started.current = true;
      onComplete();
    }
  }, [onComplete]);
  return <div className="fixed inset-0 flex items-center justify-center bg-slate-950 text-white">
    <div role="status" aria-live="polite" className="text-center p-8">
      <div aria-hidden="true" className="w-10 h-10 border-4 border-blue-900 border-t-blue-400 rounded-full animate-spin motion-reduce:animate-none mx-auto mb-6"/>
      <h2 className="text-xl font-semibold mb-3">Preparing your workspace</h2>
      <p className="text-sm text-slate-400">{status}</p>
    </div>
  </div>;
}
