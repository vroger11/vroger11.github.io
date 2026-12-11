---
comments: true
date:   2026-03-29
tags:
    - Développement
    - Python
hide:
    - navigation
excerpt: ""
---

!!! note "Note"
    Cet article est une version traduite par IA. Si vous voulez voir le contenu original, regardez la version anglaise.

# Benchmark NumPy vs JAX vs PyTorch

## Introduction

En calcul numérique avec Python, trois bibliothèques dominent le paysage : **NumPy**, **JAX** et **PyTorch**.
Chacune a ses propres forces.
NumPy est la bibliothèque fondamentale pour les tableaux, JAX apporte la différentiation automatique et la compilation XLA, et PyTorch propose un framework de deep learning flexible avec une exécution en mode eager.

Mais comment se comparent-elles en termes de performances brutes sur des opérations numériques courantes ?
Cet article parcourt une suite de benchmarks qui oppose les trois bibliothèques sur CPU et GPU, à travers différents types d'opérations et tailles de tenseurs.

## Matériel de test

Tous les benchmarks ont été exécutés sur le système suivant :

| Composant | Spécification |
|-----------|---------------|
| **GPU**   | NVIDIA GeForce RTX 4060 |
| **CPU**   | AMD Ryzen 7 5700X |
| **RAM**   | 32 Go DDR4 @ 3800 MT/s |

Les versions des bibliothèques utilisées au moment de la rédaction étaient les suivantes :

| Bibliothèque | Version |
|-----------|---------------|
| JAX   | 0.9.2 avec CUDA 12 (le build CUDA 13 ne fonctionnait pas de mon côté) |
| PyTorch   | 2.10.0 avec CUDA 13 |
| NumPy   |  2.4.3 |

Toutes les bibliothèques ont été installées via `uv`, donc toutes les optimisations n'étaient pas nécessairement activées.
Mais comme la plupart des projets Python s'appuient désormais sur `uv`, cela représente le workflow habituel d'un développeur Python.

Vous pouvez exécuter mon benchmark sur votre machine en utilisant le [code source](https://github.com/vroger11/python-numerical-libs-bench).

## Opérations benchmarkées

La suite couvre cinq opérations numériques fondamentales, chacune testée à deux échelles : une **petite** taille de tenseur et une **grande** taille de tenseur.
Cela permet de révéler comment les caractéristiques d'overhead et de débit évoluent avec le volume de données.

### 1. Opérations élément par élément

L'addition, la multiplication et le sinus élément par élément sont les opérations de base du calcul sur tableaux.
Ces opérations sont limitées par la bande passante mémoire et testent l'efficacité avec laquelle chaque bibliothèque fait transiter les données à travers des kernels simples par élément.

Pour ce test, la configuration était la suivante :

- **Petit :** tableaux de taille 1 000
- **Grand :** tableaux de taille 1 000 000
- **Itérations :** 500 (petit), 100 (grand)

Pour chaque bibliothèque, le benchmark exécute :

$$\text{result}_1 = a + b, \quad \text{result}_2 = a \times b, \quad \text{result}_3 = \sin(a)$$

À petite taille, l'overhead de dispatch domine. Le temps de lancement d'un kernel ou d'appel à une extension C compte plus que le calcul lui-même. À grande taille, la bande passante mémoire et la vectorisation prennent le dessus.

Cela est illustré dans les figures suivantes :

![element wise small](../../../assets/images/dataviz/numerical_benchmark/Element-wise_Ops_(Small).svg)

![element wise large](../../../assets/images/dataviz/numerical_benchmark/Element-wise_Ops_(Large).svg)

À petite échelle, PyTorch CPU et NumPy sont quasi à égalité (~4 ms pour 500 itérations), tandis que JAX subit un lourd overhead de dispatch (~170 ms) quel que soit le device.

À grande échelle, PyTorch GPU est le grand gagnant (0.021 s), environ 50x plus rapide que NumPy (1.07 s). JAX CPU et GPU se situent tous deux autour de 0.155 s sans différence notable entre les devices, suggérant que les tableaux ne sont pas assez grands pour que le chemin GPU de JAX surpasse son backend XLA sur CPU.

### 2. Multiplication matricielle

La multiplication matricielle est l'opération la plus importante en calcul scientifique et en deep learning. Elle est limitée par le calcul et bénéficie énormément des bibliothèques BLAS optimisées et des tensor cores du GPU.

Pour ce test, la configuration était la suivante :

- **Petit :** matrices $100 \times 100$
- **Grand :** matrices $2000 \times 2000$
- **Itérations :** 200 (petit), 50 (grand)

L'opération réalisée dans ce test est :

$$C = A \cdot B, \quad A \in \mathbb{R}^{n \times n}, \; B \in \mathbb{R}^{n \times n}$$

C'est typiquement là où l'accélération GPU brille. Pour le cas $2000 \times 2000$, le calcul implique $2 \times 2000^3 = 16 \times 10^9$ opérations en virgule flottante. Vous pouvez bien sûr ajuster `main.py` si vous avez un meilleur GPU que le mien.

![matmult small](../../../assets/images/dataviz/numerical_benchmark/Matrix_Multiplication_(Small).svg)

![matmult large](../../../assets/images/dataviz/numerical_benchmark/Matrix_Multiplication_(Large).svg)

À petite échelle, NumPy et PyTorch CPU sont essentiellement à égalité (~5.7 ms), JAX étant en retrait à cause de l'overhead de dispatch.

Les résultats à grande échelle sont les plus surprenants de tout ce benchmark : les cinq configurations se situent dans un intervalle de 15 % (3.4 s à 4.0 s). PyTorch CPU est marginalement le plus rapide (3.42 s), tandis que NumPy et JAX GPU sont les plus lents (~4.0 s). Cela s'explique probablement par le fait qu'à 2000x2000 en float64, toutes les bibliothèques CPU finissent par appeler les mêmes routines BLAS sous-jacentes (OpenBLAS ou MKL), et le GPU n'a pas assez de travail pour compenser l'overhead de lancement des kernels. Si vous connaissez une raison plus profonde à cette convergence, n'hésitez pas à la partager.

### 3. Calcul de gradient

La différentiation automatique est ce qui distingue JAX et PyTorch de NumPy. Ce benchmark compare :

- **NumPy :** Gradient par différences finies numériques (perturbation élément par élément)
- **JAX :** `jax.grad` avec autodiff en mode reverse
- **PyTorch :** `torch.autograd` via `.backward()`

!!! note "Note"
    NumPy n'a pas d'autodiff intégré, donc nous utilisons les différences finies (une passe forward par paramètre). C'est intentionnellement désavantageux pour mettre en évidence l'importance de l'autodiff analytique.

La fonction de coût utilisée pour ce test est :

$$\mathcal{L}(w, x) = \sum_{i} (w_i \cdot x_i)^2$$

et le benchmark mesure le temps de calcul de $\nabla_w \mathcal{L}$.

Pour ce test, la configuration était la suivante :

- **Petit :** vecteurs de taille 100
- **Grand :** vecteurs de taille 10 000
- **Itérations :** 100 (petit), 20 (grand)

L'approche par différences finies de NumPy nécessite $O(n)$ passes forward (une par paramètre), ce qui la rend drastiquement plus lente à mesure que $n$ croit. JAX et PyTorch calculent le gradient complet en une seule passe backward avec un overhead $O(1)$ par rapport à la passe forward.

![gradient small](../../../assets/images/dataviz/numerical_benchmark/Gradient_Computation_(Small).svg)

![gradient large](../../../assets/images/dataviz/numerical_benchmark/Gradient_Computation_(Large).svg)

À petite échelle, PyTorch CPU est le plus rapide (6.6 ms), suivi de NumPy (30.8 ms) qui reste compétitif malgré son approche en O(n). JAX subit de nouveau sa taxe de dispatch (~400 ms).

À grande échelle, le coût O(n) des différences finies devient dévastateur : NumPy prend 2.16 s tandis que PyTorch CPU termine en 2.1 ms, soit un facteur **1000x**. PyTorch domine sur CPU comme sur GPU, JAX se situant entre les deux (~0.25 s).

### 4. Transformée de Fourier rapide (FFT)

La FFT est essentielle en traitement du signal, en simulations physiques et en méthodes spectrales.
Sa complexité est en $O(n \log n)$ et elle sollicite un chemin de code très différent des routines d'algèbre linéaire.

Pour ce test, la configuration était la suivante :

- **Petit :** tableaux de taille 1 000
- **Grand :** tableaux de taille 1 000 000
- **Itérations :** 500 (petit), 50 (grand)

![fft small](../../../assets/images/dataviz/numerical_benchmark/FFT_(Small).svg)

![fft large](../../../assets/images/dataviz/numerical_benchmark/FFT_(Large).svg)

À petite échelle, PyTorch CPU et NumPy sont quasi identiques (~5.5 ms), battant tous deux JAX d'un facteur ~20x.

À grande échelle, PyTorch GPU prend la tête (0.040 s), suivi de JAX CPU et GPU (~0.12 s), puis PyTorch CPU (0.15 s). NumPy est le plus lent à 1.71 s, environ 43x plus lent que PyTorch GPU.

Je savais déjà que PyTorch serait plus rapide que NumPy pour la FFT, même sur CPU. J'en ai fait l'expérience dans un précédent post où le passage des pipelines de traitement du signal de NumPy à PyTorch avait apporté des gains de performance significatifs.

### 5. Tri

Le tri est une opération basée sur les comparaisons, difficile à paralléliser efficacement.
Il teste un pattern algorithmique fondamentalement différent des opérations arithmétiques précédentes, car il repose sur des branchements et des accès mémoire dépendants des données.

Pour ce test, la configuration était la suivante :

- **Petit :** tableaux de taille 1 000
- **Grand :** tableaux de taille 1 000 000
- **Itérations :** 200 (petit), 50 (grand)

![sorting small](../../../assets/images/dataviz/numerical_benchmark/Sorting_(Small).svg)

![sorting large](../../../assets/images/dataviz/numerical_benchmark/Sorting_(Large).svg)

À petite échelle, NumPy est le plus rapide (1.0 ms), suivi de PyTorch CPU (3.1 ms). JAX est de nouveau freiné par l'overhead de dispatch (~250 ms).

À grande échelle, le tri révèle une faiblesse majeure de PyTorch CPU : il prend 3.79 s, soit environ 9.5x plus lent que NumPy (0.40 s) et 70x plus lent que PyTorch GPU (0.054 s). JAX CPU et GPU s'en sortent tous deux bien (~0.086 s), suggerant que son tri compilé par XLA est significativement plus efficace que l'implémentation CPU de PyTorch. PyTorch GPU se reprend et prend la tête, confirmant que le goulot d'étranglement est spécifique au chemin CPU de tri de PyTorch.

## Méthodologie et pièges

Obtenir des benchmarks précis avec ces bibliothèques est plus difficile qu'il n'y paraît.
Plusieurs subtilités peuvent produire des résultats très trompeurs si elles ne sont pas correctement gérées.
Prenez mes résultats avec précaution et n'hésitez pas à contribuer si vous trouvez une erreur.
Voici ce que j'ai mis en place pour limiter les biais.

### Dispatch asynchrone

JAX et PyTorch (sur GPU) dispatchent les opérations de manière **asynchrone**.
Quand on appelle `jnp.matmul(...)` ou `torch.matmul(...)`, la fonction retourne immédiatement -- le calcul n'est pas encore terminé.
Si on encapsule cela dans `timeit` naïvement, on mesure le temps de *lancement* du kernel (microsecondes) au lieu du temps d'*exécution* (millisecondes).

**Correction :**
- **JAX :** Appeler `.block_until_ready()` sur chaque résultat pour forcer l'exécution synchrone.
- **PyTorch GPU :** Appeler `torch.cuda.synchronize()` après chaque groupe d'opérations.

### Transfert host-device dans la boucle de mesure

Une erreur fréquente est de convertir les tableaux à l'intérieur du lambda mesuré :

```python
# MAUVAIS : mesure le transfert + le calcul
lambda: jnp.matmul(jnp.array(mat1), jnp.array(mat2))

# BON : mesure le calcul uniquement
jnp_mat1 = jnp.array(mat1)  # pre-alloue
jnp_mat2 = jnp.array(mat2)
lambda: jnp.matmul(jnp_mat1, jnp_mat2).block_until_ready()
```

Tous les tenseurs et tableaux sont pré-alloués sur le device cible avant le début de la mesure, de sorte que les benchmarks mesurent le calcul pur.

### Accumulation des gradients

PyTorch accumule les gradients par défaut. Si on réutilise un tenseur avec `requires_grad=True` sur plusieurs appels `.backward()` sans remettre les gradients à zéro, on obtient des valeurs incorrectes et une consommation mémoire croissante. Le benchmark crée un nouveau tenseur à chaque itération pour éviter ce problème.

### Préchauffage JIT

JAX trace et compile les fonctions lors de leur premier appel via XLA. La première invocation est significativement plus lente que les suivantes. Le benchmark utilise suffisamment d'itérations (100-500 pour les petites tailles, 20-50 pour les grandes) pour que le coût de compilation soit amorti, bien qu'un appel de préchauffage dédié puisse encore améliorer la précision. Cela signifie que les résultats de JAX dans ce benchmark incluent une légère pénalité d'overhead JIT, en particulier sur les benchmarks à faible nombre d'itérations.

## Synthèse

### Petit vs. Grand : l'histoire de l'overhead

À petite taille, tout se joue sur l'**overhead** : coût d'appel des fonctions Python, latence de lancement des kernels, compilation JIT. NumPy, avec sa fine couche d'extension C, a souvent l'overhead le plus faible, et PyTorch CPU suit de près. JAX paie une taxe de dispatch significative sur chaque benchmark à petite échelle.

À grande taille, la donne s'inverse en faveur du **débit** : largeur SIMD, bande passante mémoire, parallélisme GPU. C'est là que le compilateur XLA de JAX et les kernels CUDA de PyTorch prennent l'avantage.

Voici un résumé de la situation sur ma configuration :

![synthese petits tenseurs](../../../assets/images/dataviz/numerical_benchmark/summary_small.svg)

![synthese grands tenseurs](../../../assets/images/dataviz/numerical_benchmark/summary_large.svg)

## Lancer les benchmarks

La suite de benchmarks est empaquetée sous forme de module Python et peut être lancée depuis la ligne de commande :

```bash
uv run main.py --output-dir benchmark_plots
```

Cela va :

1. Exécuter les cinq catégories de benchmarks aux deux tailles de tenseurs (10 configurations au total).
2. Générer les graphiques de comparaison au format SVG dans le répertoire spécifié.

Le flag `--output-dir` contrôle où les graphiques sont sauvegardés (par défaut : `benchmark_plots/`).

## Conclusion

Aucune bibliothèque n'est universellement la plus rapide. Le bon choix dépend de votre charge de travail. Malgré cela, j'utilise PyTorch par défaut sur nombre de mes projets.

!!! warning "Attention"
    Ce benchmark ne prend pas en compte l'accumulation d'opérations asynchrones que PyTorch et JAX peuvent réaliser.

Le point clé à retenir : **benchmarkez toujours sur votre propre charge de travail et votre propre matériel**, et ne vous attendez pas à ce que NumPy soit la meilleure solution, même sur de petits tenseurs.

---

Merci d’avoir lu, j’espère que ce post t’a été utile et inspirant.

Si vous avez des remarques ou suggestions, n’hésite pas à partager tes idées ou conseils.
