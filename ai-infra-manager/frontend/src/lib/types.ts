export type Role = "viewer" | "operator" | "admin";

export interface Me {
  username: string;
  role: Role;
}
