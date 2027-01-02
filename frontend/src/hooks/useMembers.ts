import { useCallback, useEffect, useState } from "react";
import { listMembers } from "../api/client";
import type { Member } from "../api/types";

interface MembersState {
  members: Member[] | null;
  error: unknown;
  reload: () => void;
}

export function useMembers(projectId: string): MembersState {
  const [members, setMembers] = useState<Member[] | null>(null);
  const [error, setError] = useState<unknown>(null);

  const reload = useCallback(() => {
    setError(null);
    listMembers(projectId).then(setMembers, setError);
  }, [projectId]);

  useEffect(reload, [reload]);

  return { members, error, reload };
}
