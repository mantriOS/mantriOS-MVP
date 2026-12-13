import { useState } from "react";
import { AlertCircle, ExternalLink, FileText, LoaderCircle, Paperclip } from "lucide-react";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api";
import { fetchPetitionDocumentUrl, usePetitionDocuments } from "@/services/api";

interface PetitionDocumentsProps {
  petitionId: number;
}

function formatFileSize(bytes: number | null): string | null {
  if (bytes === null || !Number.isFinite(bytes)) return null;
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function PetitionDocuments({ petitionId }: PetitionDocumentsProps) {
  const { data: documents = [], isLoading, error, refetch } = usePetitionDocuments(petitionId);
  const [openingDocumentId, setOpeningDocumentId] = useState<number | null>(null);
  const [openError, setOpenError] = useState<string | null>(null);

  const openDocument = async (documentId: number) => {
    setOpenError(null);

    // Open the tab synchronously from the click handler so browser popup blockers
    // do not reject it while the API request for the signed URL is in flight.
    const previewTab = window.open("about:blank", "_blank");
    if (!previewTab) {
      setOpenError("Allow pop-ups for this site to open the document.");
      return;
    }

    previewTab.opener = null;
    previewTab.document.title = "Loading document…";
    setOpeningDocumentId(documentId);

    try {
      const result = await fetchPetitionDocumentUrl(petitionId, documentId);
      previewTab.location.replace(result.url);
    } catch (err) {
      previewTab.close();
      setOpenError(
        err instanceof ApiError
          ? err.message
          : "Could not create a secure link for this document. Please try again.",
      );
    } finally {
      setOpeningDocumentId(null);
    }
  };

  return (
    <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-2xs space-y-4">
      <div className="flex items-center justify-between border-b border-slate-100 pb-3">
        <h2 className="flex items-center gap-2 text-xs font-bold text-slate-900 uppercase tracking-wider">
          <Paperclip className="size-4 text-slate-600" /> Email Documents
          {!isLoading && (
            <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[10px] text-slate-600">
              {documents.length}
            </span>
          )}
        </h2>
      </div>

      {isLoading ? (
        <div className="flex items-center gap-2 py-3 text-sm text-slate-500" role="status">
          <LoaderCircle className="size-4 animate-spin" /> Loading attachments…
        </div>
      ) : error ? (
        <div className="flex items-start justify-between gap-4 rounded-lg bg-rose-50 p-3 text-sm text-rose-800">
          <span className="flex items-start gap-2">
            <AlertCircle className="mt-0.5 size-4 shrink-0" />
            Could not load this petition’s documents.
          </span>
          <Button variant="outline" size="sm" onClick={() => void refetch()}>
            Retry
          </Button>
        </div>
      ) : documents.length === 0 ? (
        <p className="py-2 text-sm text-slate-500">No documents were attached to the email.</p>
      ) : (
        <ul className="divide-y divide-slate-100">
          {documents.map((document) => {
            const size = formatFileSize(document.file_size_bytes);
            const isOpening = openingDocumentId === document.id;

            return (
              <li key={document.id} className="flex flex-wrap items-center justify-between gap-3 py-3 first:pt-0 last:pb-0">
                <div className="flex min-w-0 items-center gap-3">
                  <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-indigo-50 text-indigo-700">
                    <FileText className="size-4" />
                  </span>
                  <div className="min-w-0">
                    <p className="break-all text-sm font-medium text-slate-900">{document.filename}</p>
                    <p className="mt-0.5 text-xs text-slate-500">
                      {[document.mime_type, size].filter(Boolean).join(" · ") || "Email attachment"}
                    </p>
                  </div>
                </div>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  className="shrink-0"
                  disabled={openingDocumentId !== null}
                  onClick={() => void openDocument(document.id)}
                >
                  {isOpening ? (
                    <LoaderCircle className="mr-2 size-3.5 animate-spin" />
                  ) : (
                    <ExternalLink className="mr-2 size-3.5" />
                  )}
                  {isOpening ? "Opening…" : "Open document"}
                </Button>
              </li>
            );
          })}
        </ul>
      )}

      {openError && (
        <p className="flex items-start gap-2 text-xs text-rose-700" role="alert">
          <AlertCircle className="mt-0.5 size-3.5 shrink-0" /> {openError}
        </p>
      )}

      {documents.length > 0 && !error && (
        <p className="text-[11px] text-slate-400">Documents open using a temporary secure link.</p>
      )}
    </section>
  );
}
