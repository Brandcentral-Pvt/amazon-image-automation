import {
  createContext,
  useContext,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ApiClient,
  readConnection,
  readOutputFolder,
  storeConnection,
  storeOutputFolder,
  withOutputFolder,
} from "./lib/api";
import type { Connection } from "./types";

interface Session {
  api: ApiClient | null;
  connection: Connection | null;
  connect: (value: Connection | null) => void;
  output: string;
  setOutput: (value: string) => void;
}
const SessionContext = createContext<Session | null>(null);

export function SessionProvider({ children }: { children: ReactNode }) {
  const [connection, setConnection] = useState<Connection | null>(
    readConnection,
  );
  const [output, setOutputState] = useState(readOutputFolder);
  const queries = useQueryClient();
  const api = useMemo(
    () => (connection ? new ApiClient(connection) : null),
    [connection],
  );
  function connect(value: Connection | null) {
    void queries.cancelQueries();
    queries.clear();
    storeConnection(value);
    setConnection(value);
  }
  function setOutput(value: string) {
    const next = storeOutputFolder(value);
    if (next !== output) {
      void queries.invalidateQueries();
      setOutputState(next);
    }
  }
  return (
    <SessionContext.Provider
      value={{ api, connection, connect, output, setOutput }}
    >
      {children}
    </SessionContext.Provider>
  );
}

export function useSession() {
  const value = useContext(SessionContext);
  if (!value) throw new Error("Session context is missing.");
  return value;
}

export function useApi() {
  const { api } = useSession();
  if (!api) throw new Error("Connect to the API first.");
  return api;
}

export function useResource<T>(
  path: string,
  interval: number | false | ((data: T | undefined) => number | false) = false,
  enabled = true,
) {
  const api = useApi();
  const { output } = useSession();
  const scopedPath = withOutputFolder(path, output);
  return useQuery<T, Error>({
    queryKey: [api.key, scopedPath],
    queryFn: ({ signal }) => api.get<T>(scopedPath, signal),
    enabled,
    retry: false,
    staleTime: 2000,
    refetchInterval:
      typeof interval === "function"
        ? (query) => interval(query.state.data)
        : interval,
    refetchIntervalInBackground: false,
  });
}
