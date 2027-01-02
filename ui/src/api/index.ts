/**
 * The REST API as the interface uses it; nothing outside `src/api/` calls `fetch`.
 *
 * @remarks
 * Importing this module connects the step-up ceremony to `api.request`, so a request that
 * needs a fresh passkey touch asks for one and is sent once more; a person linked to the
 * identity provider is sent there instead, and the request is not sent again.
 * @packageDocumentation
 */
import { setStepUp } from "./client";
import { confirmPresence } from "./stepUpFirst";

setStepUp(confirmPresence);

export {
  getPrincipal,
  isAdministrator,
  listInvites,
  listPeople,
  listRecoveryLinks,
  PEOPLE_LIMIT,
  withdrawInvite,
  withdrawRecoveryLink,
} from "./access";
export type { InviteOut, RecoveryLinkOut } from "./access";
export { endSessions, listPasskeys, listSessions, removePasskey } from "./account";
export type { PasskeyOut } from "./account";
export { getTableTree, listTables, TABLE_SORTS } from "./catalog";
export type {
  HealthSummaryOut,
  OwnerOut,
  PlaceAction,
  SortOrder,
  TableListItemOut,
  TableMatchOut,
  TableSort,
  TableTreeOut,
} from "./catalog";
export { ApiError, onUnauthorized, pageWalk } from "./client";
export { getTerm, listTerms } from "./glossary";
export type { RelatedTermOut, TermLinkOut } from "./glossary";
export { getAttention, getGetStarted, getWork, markCredentialRotated } from "./home";
export type {
  AttentionItemOut,
  AttentionKind,
  GetStartedOut,
  GetStartedStepId,
  WorkRepositoryOut,
} from "./home";
export { describeLink, redeemLink } from "./links";
export type { LinkDescriptionOut } from "./links";
export { changeInterfaceState, getInfo, getInterfaceState, listRecent, recordOpened } from "./me";
export type { InterfaceStateOut, RecentOut } from "./me";
export {
  createPackageIndex,
  deletePackageIndex,
  getPackageIndex,
  listPackageIndexes,
  updatePackageIndex,
} from "./packageIndexes";
export type {
  PackageIndexChanges,
  PackageIndexCredentialOut,
  PackageIndexOut,
} from "./packageIndexes";
export { addPasskey, signInWithPasskey } from "./passkeys";
export {
  PICTURE_MAX_BYTES,
  PICTURE_TYPES,
  changedPicture,
  pictureUrl,
  releasePicture,
  removePicture,
  setPicture,
  watchPictures,
} from "./pictures";
export {
  dismissNotice,
  getSession,
  listNotices,
  myAccess,
  signOut,
  signOutEverywhere,
} from "./session";
export type { AccessOut, NoticeOut, SessionOut } from "./session";
export {
  createRepository,
  deleteRepository,
  generateDeployKey,
  getRepository,
  getRepositoryPage,
  listRepositories,
  makeMissingDeployKeys,
  replaceDeployKey,
  requestProbe,
  updateRepository,
  waitForProbe,
} from "./repositories";
export type {
  DeployKeyOut,
  HostKeyOut,
  RepositoryChanges,
  RepositoryCreate,
  RepositoryOut,
  RepositoryProbeIn,
  RepositoryProbeOut,
  TrustedHostKeyOut,
} from "./repositories";
export { getSignInSettings } from "./settings";
export type { SignInSettingsOut } from "./settings";
export {
  ACTIVE_STATUSES,
  cancelQuery,
  describeColumn,
  describeTable,
  getDefinition,
  getDefinitionFile,
  getLineage,
  getQueryStatus,
  getResultPage,
  getTable,
  getTableHealth,
  listGrantsAt,
  listInstanceGrants,
  myPermissions,
  submitPreview,
} from "./table";
export type {
  ColumnMaskOut,
  ColumnOut,
  GrantLevel,
  GrantOut,
  GraphNodeOut,
  GraphOut,
  ModelReferenceOut,
  PermissionOut,
  PermissionsOut,
  QueryRunStatus,
  QueryStatusOut,
  ResultPageOut,
  RowFilterOut,
  ScopeOut,
  TableAction,
  TableDefinitionFileOut,
  TableDefinitionOut,
  TableHealthOut,
  TableOut,
  TableRef,
  TextChange,
  ViaOut,
} from "./table";
export {
  compactTable,
  dropArtifact,
  dropTable,
  getRetention,
  MAINTENANCE_DEFAULTS,
  maintainTable,
  rebuildTable,
  setRetention,
} from "./manage";
export type { OrphanOut, RetentionRule, TableRebuildOut, TableRetentionOut } from "./manage";
export { createExternalTable, createNamespace, deleteNamespace } from "./namespaces";
export type { ExternalFormat } from "./namespaces";
export { getCatalogLanguages, getTextLanguage, setTextLanguage } from "./textLanguage";
export { listRaw } from "./raw";
export type { RawEntryOut } from "./raw";
export {
  BROWSER_DOWNLOAD_LIMIT,
  deleteVersion,
  DownloadMismatch,
  downloadFile,
  getArtifact,
  getVersion,
  listUploads,
  listVersions,
  withdrawUpload,
} from "./artifacts";
export type {
  ArtifactFileOut,
  ArtifactKeptOut,
  ArtifactOut,
  ArtifactUploadOut,
  ArtifactVersionDeletedOut,
  ArtifactVersionOut,
} from "./artifacts";
export { getScheduler, getStatus } from "./status";
export type {
  InstanceStatusOut,
  StatusDetailOut,
  StatusWorkerOut,
  WorkerCachesOut,
} from "./status";
export {
  createConnection,
  deleteConnection,
  getConnection,
  listConnectionEnvironments,
  listConnections,
  requestConnectionTest,
  testAllConnections,
  updateConnection,
} from "./connections";
export type {
  ConnectionCreateIn,
  ConnectionEnvironmentOut,
  ConnectionKind,
  ConnectionLastTestOut,
  ConnectionOut,
  ConnectionQueuedTestOut,
  ConnectionRunFailureOut,
  ConnectionTestOutcome,
  ConnectionUpdateIn,
} from "./connections";
