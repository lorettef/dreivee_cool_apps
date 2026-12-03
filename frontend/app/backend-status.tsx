"use client";

import { Info, Server, RefreshCw } from "lucide-react";
import { useGetHealth } from "@/shared/api/generated/hooks/useGetHealth";
import { Button } from "@/shared/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/popover";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/shared/ui/tooltip";

const states = {
  loading: {
    label: "Проверяем связь…",
    hint: "Ожидаем ответ сервера.",
    style: "bg-muted text-muted-foreground",
  },
  success: {
    label: "Соединение установлено",
    hint: "Сервер ответил. Хранилища данных доступны.",
    style: "bg-accent text-accent-foreground",
  },
  error: {
    label: "Связь не подтверждена",
    hint: "Не удалось проверить связь с сервером и хранилищами данных. Попробуйте ещё раз.",
    style: "bg-error-surface text-destructive",
  },
};

export function BackendStatus({ apiOrigin }: { apiOrigin: string }) {
  const { data, isError, isFetching, isPending, refetch } = useGetHealth({
    client: { baseURL: apiOrigin },
    query: { retry: false, networkMode: "always" },
  });

  const checking = isPending || isFetching;
  const available = !isError && data?.status === "ok";
  const state = checking ? states.loading : available ? states.success : states.error;

  return (
    <section aria-label="Связь с сервером" className="flex flex-wrap items-center gap-x-3 gap-y-2">
      <h2 className="flex items-center gap-2 text-sm font-medium"><Server size={16} aria-hidden="true" />Связь с сервером</h2>
      <div className="flex flex-wrap items-center gap-2">
        <span className="sr-only" role="status">{state.label}</span>
        <Popover>
          <TooltipProvider delayDuration={200}>
            <Tooltip>
              <TooltipTrigger asChild>
                <PopoverTrigger asChild>
                  <button type="button" className={`status-trigger ${state.style}`}>
                    <span aria-hidden="true" className="size-2 rounded-full bg-current" />
                    {state.label}<Info size={15} aria-hidden="true" />
                  </button>
                </PopoverTrigger>
              </TooltipTrigger>
              <TooltipContent side="top" className="max-w-64">{state.hint} Нажмите для подробностей.</TooltipContent>
            </Tooltip>
          </TooltipProvider>
          <PopoverContent align="end" aria-label="Подробности проверки" className="space-y-2">
            <h3 className="font-medium">Проверка соединения</h3>
            <p className="text-sm">{state.hint}</p>
            <code className="text-xs text-muted-foreground">GET /api/health/</code>
          </PopoverContent>
        </Popover>
        {!checking && !available && (
          <Button type="button" onClick={() => void refetch()}><RefreshCw size={15} />Повторить</Button>
        )}
      </div>
    </section>
  );
}
