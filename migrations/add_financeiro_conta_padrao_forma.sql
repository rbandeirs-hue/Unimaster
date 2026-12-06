-- Liga a forma de pagamento à conta financeira de destino.
-- "Pix" é COMO o aluno pagou; "Nubank" é ONDE o dinheiro caiu. São coisas
-- diferentes: duas academias podem receber Pix em contas distintas, e a mesma
-- academia pode receber dinheiro no caixa físico e Pix no banco.
ALTER TABLE formas_pagamento ADD COLUMN id_conta_padrao INT NULL AFTER id_catalogo;
