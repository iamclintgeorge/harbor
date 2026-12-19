export type AppStatus = 'deploying' | 'running' | 'stopped' | 'partial' | 'out_of_memory' | 'error'

export interface Container {
  service: string
  container: string
  state: string
  status: string
  exit_code: number
}

export interface Deployment {
  name: string
  status: AppStatus
  error: string
  source: string
  catalog_app: string
  catalog_commit: string
  memory_mb: number
  cpus: number
  ports: number[]
  subdomain: string
  public: boolean
  gpu: boolean
  proxy_service: string
  proxy_port: number
  url: string | null
  created_at: string
  updated_at: string
  containers: Container[]
  log?: string
  compose?: string
}

export interface Budget {
  used_mb: number | null
  available_mb: number
  total_mb: number
  reserve_mb: number
  harbor_mb: number
  harbor_cpus: number
  allocated_mb: number
  free_mb: number
  default_app_mb: number
  default_app_cpus: number
  // Apps were given more than there is, which is fine until they all want it.
  overcommitted: boolean
  // Apps really use nearly all of it, so Harbor refuses new ones.
  full: boolean
  tier: string
}

export interface AgentInfo {
  agent_version: string
  docker_version: string | null
  compose_version: string | null
  cgroup_driver: string | null
  cgroup_version: number
  slices: boolean
  nginx: boolean
  mdns: boolean
}

export type HostnameStyle = 'nested' | 'flat'

export interface HarborSettings {
  lan_name: string
  lan_enabled: boolean
  hostname_style: HostnameStyle
  lan_ip: string | null
  nginx: boolean
  mdns: boolean
  dashboard_url: string | null
  hostname_pattern: string | null
  storage_roots: string[]
  base_domain: string
  letsencrypt_email: string
  dashboard_public: boolean
  backup_keep: number
  backup_nightly: boolean
  certbot: boolean
  dashboard_certificate: CertificateStatus
  errors?: string[]
}

export interface ValidationResult {
  services: Record<string, number[]>
  ports: number[]
}

export interface AppStats {
  name: string
  memory_mb: number | null
  memory_limit_mb: number | null
  // Times the kernel stopped a part of the app for its memory since it started.
  out_of_memory: number
  cpu_percent: number | null
}

export interface CatalogRepo {
  repo: string
  commit: string | null
  synced_at: string | null
}

export interface CatalogApp {
  id: string
  name: string
  short_desc: string
  categories: string[]
  version: string
  port: number
  problems: string[]
  repo: string
}

export interface CatalogField {
  env_variable: string
  label: string
  type: 'text' | 'password' | 'email' | 'number' | 'fqdn' | 'ip' | 'fqdnip' | 'url' | 'random' | 'boolean'
  required: boolean
  hint: string
  placeholder: string
  min: number | null
  max: number | null
  options: { label: string; value: string }[]
  default: string | number | boolean | null
  warning: string
}

export interface CatalogAppDetail extends CatalogApp {
  description: string
  website: string
  source: string
  fields: CatalogField[]
  uses_storage: boolean
  commit: string
}

export interface CertificateStatus {
  state: 'none' | 'issuing' | 'valid' | 'error'
  error: string
  expires_at: string | null
  hostnames: string[]
}

export interface PublicStatus extends CertificateStatus {
  name: string
  public: boolean
  url: string | null
}

export interface HardwareInfo {
  architecture: string
  cpu_model: string
  cpus: number
  memory_mb: number
  cgroup_version: number
  render_nodes: string[]
  gpu: boolean
  swaps: { device: string; size_mb: number; priority: number }[]
  zram: { active: boolean; available: boolean; managed: boolean; suggested: boolean }
  tier: string
  reserve_mb: number
  harbor_mb: number
}

export interface Snapshot {
  snapshot: string
  name: string
  path: string
  size_bytes: number
  created_at: string
}
