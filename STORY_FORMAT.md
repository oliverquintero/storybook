# Story format for Storybook

Write (or have ChatGPT / Claude write) stories in this format, then paste them into **New story**.
Each page has the text that is **read aloud**, and under it a line that says **what the picture shows**.

```
[Portada: Aitana y Chiwini frente a un castillo hecho de estrellas, atardecer mágico]
Una mañana de sol, Aitana despertó con un ruido extraño en el jardín.
[Imagen: Aitana en pijama mira por la ventana; abajo Chiwini ladra junto al árbol de mango, luz suave de la mañana]
Rohan y Sarita llegaron corriendo. —¡Es una misión! —gritó Sarita.
[Imagen: Rohan y Sarita corren por el jardín hacia Aitana, luz dorada]
```

## Rules

| Rule | Why |
|---|---|
| One `[Imagen: …]` line right under each page's text, on its own line. | It closes the page. The text above it is narrated; the line itself is not read. |
| Optional `[Portada: …]` as the first line. | Sets the cover picture. Without it the cover shows all the characters. |
| Each page: 1–3 sentences, at most ~45 words. | One picture per page; the caption shows one sentence at a time. |
| **At most 4 named characters per picture** with FLUX on this Mac (1–3 is best); **up to 6** with OpenAI GPT Image (4 or fewer is still best; 5–6 for big group moments). | FLUX takes 4 references, so with more the extra characters share one lineup picture and details mix (glasses or bows on everyone, duplicates). GPT Image gets one reference per character and painted all five guardians plus Chiwini cleanly. The app marks pages over the story's limit with ⚠. |
| Use the characters' **exact names** (as saved in 🧒 Characters). | Names are how the app knows whose sheet to use. "Los cuatro amigos" / "todos" means the whole cast — avoid it in picture lines. |
| Every `[Imagen: …]` is a **moment of action** (running, pointing, holding hands, looking at each other) — not characters standing "in front of" something. | Character sheets face the camera; without an action the kids come out lined up like in their sheets. |
| In `[Imagen: …]`, say **who, doing what, where, and the light / time of day**. Don't describe their looks or clothes. | Their sheet already shows how they look; a different description pulls the drawing away from it. |
| **Story animals** that aren't saved characters (Milo the raccoon, a flying fox, the pandas): always name the **species**, with the same words on every page — "un pequeño mapache", "una criatura voladora con cuerpo de zorro". Never just "una criatura". They count toward the limit (4 or 6). | The app paints one reference picture per story animal and reuses it, so it looks the same on every page. A vague "criatura" has no species to paint and gets mixed with a kid. |
| **FLUX only:** with kids and a story animal together, **name the kids first** and keep the animal **a little apart**: they wave at it, point at it, follow it, it runs toward them. Avoid carrying, catching or hugging it. | Touching makes FLUX blend them (a raccoon in Aitana's blouse, a girl with fox wings). Castillo page 8 only came out clean after this rewording. The GPT prompt leaves this rule out (not yet tested on a full story). |
| Extra unnamed people ("un panadero", "sus padres") are fine, but keep them to adults or animals. | Unnamed kids get painted with a named kid's look, and you get two Aitanas. |
| No dialogue or written words in the picture line. | The picture model would try to paint letters. |
| The drawing style is chosen in the app (Picture style), not in the story. | Same story can be painted in any style. |
| Optional `[Música: misterio]` line where the mood changes. | Sets the background music from that page on (moods: aventura, acción, misterio, tensión, alegre, mágica, tierna, triunfo, calma, para dormir). Without these lines the app guesses the mood of each part from its words. |

`[Image: …]` / `[Cover: …]` / `[Music: …]` work too (English stories). Brackets are optional — "Imagen: …" at the end of a paragraph works.

## Prompt for character descriptions (attach the character's sheet)

```
Mira la imagen adjunta: es la hoja de personaje de [NOMBRE] para un libro infantil ilustrado.
Escribe su descripción para un generador de imágenes, en español, siguiendo estas reglas:

- Máximo 45 palabras en total, en 3 oraciones cortas, en este orden:
  1. "Viste …" — toda su ropa y calzado, con colores concretos (ej. "blusa blanca con flores rosas y naranjas, shorts de mezclilla azul y tenis blancos").
  2. "Lleva …" — accesorios distintivos: lentes, moño, reloj, pulsera, collar, mochila (con colores).
  3. Edad aproximada, pelo (color, largo, peinado) y tono de piel.
- Lo más distintivo primero: si alguien lo confundiría con otro personaje, di lo que lo diferencia.
- Describe solo lo que SÍ tiene. Nunca escribas "no usa", "nunca", "sin": el generador no entiende negaciones y las dibuja.
- Nada de estilo artístico, personalidad, poses ni fondo; solo su apariencia.
- Devuelve solo las 3 oraciones, sin título ni comentarios.
```

For animals, the same prompt works; the first sentence becomes the body (size, fur color, ears, tail) and "Lleva …" the collar.

## Prompt to give ChatGPT or Claude

In the app: **New story → "Want to choose each picture?"** has two buttons, one per painter. Pick the one that matches **Pictures painted by**:

| Button | For | Differences |
|---|---|---|
| **📋 Prompt for FLUX (this Mac)** | free pictures on this Mac | at most **4** characters per picture; keeps the "animal a little apart" rule |
| **📋 Prompt for GPT Image** | OpenAI pictures (paid, ~$3 USD a story) | up to **6** characters per picture (4 or fewer is best); no "animal apart" rule |

Both copy the prompt with your saved characters already filled in. Replace `[TU IDEA AQUÍ]` with your idea. The FLUX version:

```
Escribe un cuento infantil sobre: [TU IDEA AQUÍ]

Formato (importante):
- Primera línea: [Portada: …] describiendo la ilustración de la portada (también con acción: por ejemplo, corriendo hacia el castillo).
- Luego las páginas. Cada página son 1 a 3 oraciones (máximo 45 palabras) que se leerán en voz alta.
- Justo debajo de cada página, en su propia línea: [Imagen: …] diciendo qué muestra la ilustración: quién aparece (con su nombre exacto), qué está haciendo en ese momento, dónde, y la luz u hora del día.
- Cada imagen es un momento de acción, como un fotograma de película: los personajes se mueven e interactúan (corren, señalan, se toman de la mano, se miran, se agachan, abrazan, sostienen algo). Evita escenas de personajes solo parados "frente a" algo.
- Reglas de las imágenes: máximo 4 personajes con nombre por imagen (mejor menos); usa siempre sus nombres exactos; no describas su aspecto ni su ropa (ya tenemos sus dibujos); nada de diálogos ni letras escritas en la imagen.
- Animales del cuento que no están en la lista de personajes (un mapache, un zorro con alas, un panda): nómbralos siempre por su especie y con las mismas palabras en cada imagen ("un pequeño mapache"), nunca solo "una criatura" o "un ser". Cuentan dentro del máximo de 4.
- Cuando aparezcan niños y un animal del cuento, nombra primero a los niños y deja al animal un poco aparte (lo saludan, lo señalan, lo siguen, corre hacia ellos). Evita que lo carguen, lo atrapen o lo abracen: el dibujo los mezcla.
- Cuando cambie el ambiente del cuento (y al principio), escribe en su propia línea [Música: X], donde X es uno de: aventura, acción, misterio, tensión, alegre, mágica, tierna, triunfo, calma, para dormir. Úsalo pocas veces: cada ambiente debe durar varias páginas.
- Devuelve solo el cuento en este formato, sin título ni comentarios.

Personajes:
- Aitana: …
- Rohan: …
(one line per saved character — the app fills these in)
```

The GPT Image version is the same except these lines:

```
- Reglas de las imágenes: máximo 6 personajes con nombre por imagen (mejor 4 o menos; 5 o 6 solo para momentos de todo el grupo); usa siempre sus nombres exactos; no describas su aspecto ni su ropa (ya tenemos sus dibujos); nada de diálogos ni letras escritas en la imagen.
- Animales del cuento que no están en la lista de personajes (…): … Cuentan dentro del máximo de 6.
```

and it has no "Cuando aparezcan niños y un animal del cuento…" line.

Tips to add to the idea if you want: age of the listener ("para niños de 5 a 8 años"), length ("unas 12 páginas"), a lesson ("sobre compartir"), the ending ("termina con Continuará...").
