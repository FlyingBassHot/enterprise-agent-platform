-- rollback for memory-legacy-migration-20261210T013226Z
-- generated_at: 2026-12-10T01:32:41.174905+00:00
-- reverse only rows whose content_version/revision/status still match.
PRAGMA busy_timeout=30000;
BEGIN IMMEDIATE;

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '792517dc-9544-4314-b847-d6e9bff66768' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:37b2909b-77c0-446a-b986-524d6b5c68f9' AND agent_id = '37b2909b-77c0-446a-b986-524d6b5c68f9' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '804c192d-f943-48e7-832c-ac799295161f' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:37b2909b-77c0-446a-b986-524d6b5c68f9' AND agent_id = '37b2909b-77c0-446a-b986-524d6b5c68f9' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '2d1acb1b-51a2-4aa6-bf55-a3b3085e525a' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:37b2909b-77c0-446a-b986-524d6b5c68f9' AND agent_id = '37b2909b-77c0-446a-b986-524d6b5c68f9' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = 'f5042cb2-d094-4792-b58a-f60ea25307cc' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:37b2909b-77c0-446a-b986-524d6b5c68f9' AND agent_id = '37b2909b-77c0-446a-b986-524d6b5c68f9' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '9849d5e8-6793-4a7e-9955-ba7afd9a7dcb' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:b8c0bf9f-5738-4ac0-8a06-7d05a3c16cdb' AND agent_id = 'b8c0bf9f-5738-4ac0-8a06-7d05a3c16cdb' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '1b89217a-fb4e-4930-aaa8-882a14a3e6c1' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:b8c0bf9f-5738-4ac0-8a06-7d05a3c16cdb' AND agent_id = 'b8c0bf9f-5738-4ac0-8a06-7d05a3c16cdb' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = 'def56380-2146-4250-a1eb-f7412ef153bd' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:b8c0bf9f-5738-4ac0-8a06-7d05a3c16cdb' AND agent_id = 'b8c0bf9f-5738-4ac0-8a06-7d05a3c16cdb' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '7e749c18-58b6-4329-ab6c-6d4477ef6eb7' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:b8c0bf9f-5738-4ac0-8a06-7d05a3c16cdb' AND agent_id = 'b8c0bf9f-5738-4ac0-8a06-7d05a3c16cdb' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '889e8ac0-239c-4abf-b16d-91b8223e8369' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:b8c0bf9f-5738-4ac0-8a06-7d05a3c16cdb' AND agent_id = 'b8c0bf9f-5738-4ac0-8a06-7d05a3c16cdb' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '95aba421-bbb5-4992-9821-8cc1cd121756' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:b8c0bf9f-5738-4ac0-8a06-7d05a3c16cdb' AND agent_id = 'b8c0bf9f-5738-4ac0-8a06-7d05a3c16cdb' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = 'f1405cbc-31d1-4a0c-9d85-8eae2c5d6f01' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:b8c0bf9f-5738-4ac0-8a06-7d05a3c16cdb' AND agent_id = 'b8c0bf9f-5738-4ac0-8a06-7d05a3c16cdb' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '38dc04ab-e91c-49a6-8e23-593d3df7bc2c' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:b8c0bf9f-5738-4ac0-8a06-7d05a3c16cdb' AND agent_id = 'b8c0bf9f-5738-4ac0-8a06-7d05a3c16cdb' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '5d28e7f0-b6f6-475b-b68f-d930ae164776' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:b8c0bf9f-5738-4ac0-8a06-7d05a3c16cdb' AND agent_id = 'b8c0bf9f-5738-4ac0-8a06-7d05a3c16cdb' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = 'cb2037f3-7eb6-4b80-b21c-dcf24b3cca3c' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:b8c0bf9f-5738-4ac0-8a06-7d05a3c16cdb' AND agent_id = 'b8c0bf9f-5738-4ac0-8a06-7d05a3c16cdb' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '5c61f04b-e17b-40bd-8aad-122a0a2e5cff' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = 'b5ac6319-c145-4937-b90e-728bf8a8501d' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '7520f01c-d19f-4dca-839b-28bf97fd9d55' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '85fadf89-db54-424d-ab97-9da42d52a1c8' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '1bf4c9d6-68ad-464a-9166-f3291827b53e' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '816fc90a-62b6-4b57-97f9-9c6fdeaf579c' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '5ed8f6db-b9ec-4c65-ba70-5552fa66fa01' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '7bf7ff5b-69e1-46e3-8e31-7cc83f548aa7' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '64035f4b-9e2d-48d2-9037-6b95eacf289b' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '880157c0-7c26-4b93-a73f-c8021a056bb7' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '1c2cd199-9d74-4276-9993-1a4569afacbc' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = 'be60ecc5-561c-44af-9ce1-318707414b00' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '597c5ec9-c6b1-41a3-aa7e-8335fdf1fa00' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = 'df9f54a3-fcab-41f4-9e0e-000f9d03d0f2' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '20698e52-f643-4e89-815d-0dab7f2d688c' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = 'dd14a92e-e577-4280-8ed7-7d13d9aa357a' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '0d743558-f151-476f-a71b-ca9d74b8e034' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '669d7044-e13e-4f36-b2b8-0982f0a5d958' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = 'f34aac75-8ca8-4b85-9734-1b4a2fedd36f' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '3be89059-73a2-41c2-a473-bbff1f4c75dc' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '9c790b2b-faab-4c0c-82b5-c65a1406875c' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = 'ef60323b-02d1-4baf-ab03-bcbd127fd6f4' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '7a6b71c6-e235-4300-9b87-1790b2e06024' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = 'c8e6c0ca-6cc7-4448-ad5c-89cdb0a83ef4' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = 'e91338dd-2198-4514-bc94-48e15345b954' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '0239d67e-f32f-4fa4-8b9d-ecf60134b3bd' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '3b51f3c5-392e-49e1-ac2f-13e687a03267' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '5ddff4b3-1222-4e6f-9da7-3bdb40b554c1' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = 'daca5f40-b7b9-4f16-894d-e21530acc8fe' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = 'e594319e-bedc-4b7a-ad2f-e39d75e305c0' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = 'f9d7cfaf-3368-4f42-bbe3-aad519e75089' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = '504b717c-5489-40ce-aa18-089f437044b3' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

UPDATE user_memories SET agent_id = NULL, scope_key = 'agent:legacy'
 WHERE id = 'f4c4e3e0-4530-4eb1-9de7-8941f4166e86' AND user_id = '78c6c8f8-47e2-4a92-a9ec-acca7a1866da' AND scope_key = 'agent:71612739-9fde-4eec-abed-5e88880e1fb8' AND agent_id = '71612739-9fde-4eec-abed-5e88880e1fb8' AND content_version = 1 AND revision = 1 AND status = 'active';

COMMIT;
