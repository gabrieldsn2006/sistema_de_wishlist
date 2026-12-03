-- Login com GitHub (AV3): guarda o id da conta do GitHub vinculada ao usuário.
-- O create_all do SQLAlchemy não altera a tabela "users", que já existe no Aiven,
-- então esta coluna precisa ser criada manualmente no banco "wishlist".
ALTER TABLE users ADD COLUMN github_id BIGINT NULL;
ALTER TABLE users ADD UNIQUE KEY uq_users_github_id (github_id);
