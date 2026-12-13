import { useEffect, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { UserCheck, Building2, AlertTriangle, Save, CheckCircle2 } from "lucide-react";
import { savePetitionOverride } from "@/services/api";
import type { Petition } from "@/types/petition";

interface OfficerReviewSectionProps {
  petition: Petition;
  departments: string[];
}

const PRIORITIES = ["HIGH", "MEDIUM", "LOW"];
const DEPARTMENT_CODES = ["SCH", "DHE", "DTE", "UNI", "INF", "ADM", "OTH"];

export function OfficerReviewSection({ petition, departments }: OfficerReviewSectionProps) {
  const queryClient = useQueryClient();
  const [selectedDepartment, setSelectedDepartment] = useState<string>(
    petition.officer_override?.department_code || petition.analysis?.department_code || "",
  );
  const [selectedPriority, setSelectedPriority] = useState<string>(
    petition.officer_override?.priority || petition.analysis?.priority || "MEDIUM",
  );
  const [reason, setReason] = useState(petition.officer_override?.reason || "");

  const saveMutation = useMutation({
    mutationFn: () => savePetitionOverride(petition.id, {
      department_code: selectedDepartment,
      priority: selectedPriority,
      reason: reason.trim() || null,
    }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["petition", petition.id] });
    },
  });

  useEffect(() => {
    setSelectedDepartment(
      petition.officer_override?.department_code || petition.analysis?.department_code || "",
    );
    setSelectedPriority(
      petition.officer_override?.priority || petition.analysis?.priority || "MEDIUM",
    );
    setReason(petition.officer_override?.reason || "");
  }, [petition.id, petition.officer_override, petition.analysis]);

  const aiDepartment = petition.analysis?.department_code;
  const aiPriority = petition.analysis?.priority;
  const currentDepartment = petition.officer_override?.department_code || aiDepartment || "";
  const currentPriority = petition.officer_override?.priority || aiPriority || "MEDIUM";
  const hasUnsavedChanges =
    selectedDepartment !== currentDepartment ||
    selectedPriority !== currentPriority ||
    (Boolean(petition.officer_override) &&
      (reason.trim() || "") !== (petition.officer_override?.reason || ""));
  const departmentOptions = [...new Set([...DEPARTMENT_CODES, ...departments])];

  const isDepartmentOverridden = aiDepartment && selectedDepartment && selectedDepartment !== aiDepartment;
  const isPriorityOverridden = aiPriority && selectedPriority && selectedPriority !== aiPriority;

  return (
    <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-2xs space-y-5 mt-6">
      <div className="flex items-center justify-between border-b border-slate-100 pb-3">
        <h2 className="flex items-center gap-2 text-xs font-bold text-slate-900 uppercase tracking-wider">
          <UserCheck className="size-4 text-slate-600" /> Human Review / Officer Decision
        </h2>
        <span className="text-[10px] font-bold text-slate-500 uppercase tracking-wider">
          Final Decision
        </span>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
        {/* Department Selection */}
        <div className="space-y-3">
          <label className="text-[11px] font-semibold text-slate-700 uppercase tracking-wider flex items-center justify-between">
            <span className="flex items-center gap-1.5">
              <Building2 className="size-3.5 text-slate-400" /> Officer Assigned Department
            </span>
            {isDepartmentOverridden && (
              <span className="bg-amber-100 text-amber-800 text-[9px] px-1.5 py-0.5 rounded uppercase font-bold flex items-center gap-1">
                <AlertTriangle className="size-2.5" /> Override
              </span>
            )}
          </label>
          <select
            value={selectedDepartment}
            onChange={(e) => {
              setSelectedDepartment(e.target.value);
              saveMutation.reset();
            }}
            className="w-full rounded-lg border-slate-200 bg-slate-50 px-3 py-2 text-sm text-slate-900 focus:border-indigo-500 focus:ring-indigo-500/20"
          >
            <option value="" disabled>Select Department</option>
            {departmentOptions.map((dept) => (
              <option key={dept} value={dept}>
                {dept}
              </option>
            ))}
          </select>
          <div className="flex items-center justify-between text-[10px] text-slate-500 mt-1">
            <span>AI Suggested: <strong>{aiDepartment || "None"}</strong></span>
            {!isDepartmentOverridden && aiDepartment && (
              <span className="flex items-center gap-1 text-emerald-600 font-medium">
                <CheckCircle2 className="size-3" /> Matches AI
              </span>
            )}
          </div>
        </div>

        {/* Priority Selection */}
        <div className="space-y-3">
          <label className="text-[11px] font-semibold text-slate-700 uppercase tracking-wider flex items-center justify-between">
            <span className="flex items-center gap-1.5">
              <AlertTriangle className="size-3.5 text-slate-400" /> Officer Priority Assessment
            </span>
            {isPriorityOverridden && (
              <span className="bg-amber-100 text-amber-800 text-[9px] px-1.5 py-0.5 rounded uppercase font-bold flex items-center gap-1">
                <AlertTriangle className="size-2.5" /> Override
              </span>
            )}
          </label>
          <select
            value={selectedPriority}
            onChange={(e) => {
              setSelectedPriority(e.target.value);
              saveMutation.reset();
            }}
            className="w-full rounded-lg border-slate-200 bg-slate-50 px-3 py-2 text-sm text-slate-900 focus:border-indigo-500 focus:ring-indigo-500/20"
          >
            {PRIORITIES.map((priority) => (
              <option key={priority} value={priority}>
                {priority}
              </option>
            ))}
          </select>
          <div className="flex items-center justify-between text-[10px] text-slate-500 mt-1">
            <span>AI Suggested: <strong>{aiPriority || "None"}</strong></span>
            {!isPriorityOverridden && aiPriority && (
              <span className="flex items-center gap-1 text-emerald-600 font-medium">
                <CheckCircle2 className="size-3" /> Matches AI
              </span>
            )}
          </div>
        </div>
      </div>

      <div className="space-y-2">
        <label htmlFor={`override-reason-${petition.id}`} className="text-[11px] font-semibold text-slate-700 uppercase tracking-wider">
          Reason for change <span className="font-normal normal-case text-slate-400">(optional)</span>
        </label>
        <textarea
          id={`override-reason-${petition.id}`}
          value={reason}
          onChange={(e) => {
            setReason(e.target.value);
            saveMutation.reset();
          }}
          maxLength={2000}
          rows={2}
          placeholder="Briefly explain why the AI suggestion was changed."
          className="w-full resize-y rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-sm text-slate-900 focus:border-indigo-500 focus:ring-indigo-500/20"
        />
      </div>

      <div className="pt-4 border-t border-slate-100 flex justify-end">
        <div className="flex flex-col items-end gap-2">
          {saveMutation.error && (
            <p role="alert" className="text-xs text-red-600">{saveMutation.error.message}</p>
          )}
          {saveMutation.isSuccess && <p role="status" className="text-xs text-emerald-700">Assignment saved.</p>}
          {!hasUnsavedChanges && !saveMutation.isSuccess && (
            <p className="text-xs text-slate-500">No unsaved assignment changes.</p>
          )}
          <button
            type="button"
            disabled={!hasUnsavedChanges || saveMutation.isPending || !aiDepartment}
            onClick={() => saveMutation.mutate()}
            className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white transition-all hover:bg-indigo-700 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <Save className="size-3.5" />
            {saveMutation.isPending ? "Saving…" : "Save Assignment"}
          </button>
        </div>
      </div>
    </section>
  );
}
