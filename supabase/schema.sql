-- ============================================================================
-- Padel Analyse - schema Supabase
-- A executer une fois dans : Supabase > SQL Editor > New query > Run
-- ============================================================================

create table if not exists public.padel_matches (
  id              uuid primary key default gen_random_uuid(),
  owner           uuid not null references auth.users(id) on delete cascade,
  created_at      timestamptz not null default now(),
  updated_at      timestamptz not null default now(),
  titre           text,
  fichier         text not null,
  statut          text not null default 'a_calibrer'
                  check (statut in ('a_calibrer', 'pret', 'en_cours', 'termine', 'erreur')),
  progression     int not null default 0,
  message         text,
  duree_s         numeric,
  frame_path      text,          -- image du terrain pour la calibration
  frame_w         int,
  frame_h         int,
  coins           jsonb,         -- 4 coins du sol, coordonnees normalisees 0..1
  stats           jsonb,         -- resultat de l'analyse
  heatmap_path    text,
  positions_path  text
);

create index if not exists padel_matches_owner_created_idx
  on public.padel_matches (owner, created_at desc);

-- ---------------------------------------------------------------------------
-- Securite (RLS) : chacun ne voit que ses matchs.
-- Le programme du PC utilise la cle service_role et passe outre la RLS.
-- ---------------------------------------------------------------------------
alter table public.padel_matches enable row level security;

drop policy if exists "padel_select_own" on public.padel_matches;
create policy "padel_select_own" on public.padel_matches
  for select to authenticated using (owner = (select auth.uid()));

drop policy if exists "padel_update_own" on public.padel_matches;
create policy "padel_update_own" on public.padel_matches
  for update to authenticated
  using (owner = (select auth.uid()))
  with check (owner = (select auth.uid()));

drop policy if exists "padel_delete_own" on public.padel_matches;
create policy "padel_delete_own" on public.padel_matches
  for delete to authenticated using (owner = (select auth.uid()));

-- Depuis la page web, on ne peut modifier que le titre, les coins et le statut.
revoke insert, update on public.padel_matches from anon, authenticated;
grant select, delete on public.padel_matches to authenticated;
grant update (titre, coins, statut, message, progression) on public.padel_matches to authenticated;

-- ---------------------------------------------------------------------------
-- Stockage des images et resultats (bucket prive)
-- Chemins : <owner_id>/<match_id>/frame.jpg | heatmaps.png | positions.csv.gz
-- ---------------------------------------------------------------------------
insert into storage.buckets (id, name, public)
values ('padel', 'padel', false)
on conflict (id) do nothing;

drop policy if exists "padel_storage_read_own" on storage.objects;
create policy "padel_storage_read_own" on storage.objects
  for select to authenticated
  using (bucket_id = 'padel' and (storage.foldername(name))[1] = (select auth.uid())::text);

drop policy if exists "padel_storage_delete_own" on storage.objects;
create policy "padel_storage_delete_own" on storage.objects
  for delete to authenticated
  using (bucket_id = 'padel' and (storage.foldername(name))[1] = (select auth.uid())::text);

-- ---------------------------------------------------------------------------
-- Ajouts 2026-12 (nouvelle interface) : infos du match, profils de joueurs,
-- adresse du PC pour l'envoi des vidéos depuis le téléphone.
-- ---------------------------------------------------------------------------
-- Score, profils relies a J1..J4 et joueur "moi" ; modifiable depuis la page.
alter table public.padel_matches add column if not exists infos jsonb;
grant update (titre, coins, statut, message, progression, infos) on public.padel_matches to authenticated;

-- Profils de joueurs reutilises d'un match a l'autre.
create table if not exists public.padel_profils (
  id          uuid primary key default gen_random_uuid(),
  owner       uuid not null default auth.uid() references auth.users(id) on delete cascade,
  created_at  timestamptz not null default now(),
  nom         text not null check (char_length(nom) between 1 and 60),
  moi         boolean not null default false
);
alter table public.padel_profils enable row level security;
drop policy if exists "profils_own" on public.padel_profils;
create policy "profils_own" on public.padel_profils
  for all to authenticated
  using (owner = (select auth.uid())) with check (owner = (select auth.uid()));
grant select, insert, update, delete on public.padel_profils to authenticated;

-- Adresse publique (tunnel) du PC, ecrite par le PC avec la cle service_role.
create table if not exists public.padel_pc (
  owner       uuid primary key references auth.users(id) on delete cascade,
  upload_url  text,
  vu_le       timestamptz not null default now()
);
alter table public.padel_pc enable row level security;
drop policy if exists "pc_select_own" on public.padel_pc;
create policy "pc_select_own" on public.padel_pc
  for select to authenticated using (owner = (select auth.uid()));
revoke insert, update, delete on public.padel_pc from anon, authenticated;
grant select on public.padel_pc to authenticated;
